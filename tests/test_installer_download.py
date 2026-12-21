"""Exercise resume and publication at the install boundary without fetching model weights."""
import hashlib
import http.client
import io
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from installer import download


class Reply(io.BytesIO):
    def __init__(self, data, status, **headers):
        super().__init__(data)
        self.status = status
        self.headers = headers


class Downloader(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "target"
        self.body = b"0123456789abcdef"
        self.item = dict(path="model/file.bin", bytes=len(self.body), url="https://models.invalid/file",
                         sha256=hashlib.sha256(self.body).hexdigest())
        self.part = self.root / "model/file.bin.part"
        self.final = self.root / self.item["path"]
        self.seen = []

    def ranged(self, req, timeout):
        raw = req.get_header("Range")
        self.seen.append(raw)
        first, last = map(int, raw.removeprefix("bytes=").split("-"))
        return Reply(self.body[first:last + 1], 206, **{
            "Content-Range": f"bytes {first}-{last}/{len(self.body)}",
            "Content-Length": str(last - first + 1),
        })

    def transfer(self, op):
        download.install(self.root, [self.item], open_url=op, block_size=8,
                         report=lambda _: None, sleep=lambda _: None)

    def gui_transfer(self, *, items=None, **kwargs):
        updates = []
        marker = self.root.parent / "pause.requested"
        path = marker.with_name("transfer.json")
        replace = download.os.replace

        def record(src, dst):
            replace(src, dst)
            if dst == path:
                self.assertEqual(Path(src).parent, path.parent)
                updates.append(json.loads(path.read_text(encoding="utf-8")))

        clock = Mock()
        clock.monotonic.side_effect = itertools.count(0, 1)
        with patch.object(download, "time", clock), patch.object(download.os, "replace", record):
            download.install(self.root, items or [self.item], pause_file=marker, report=lambda _: None,
                             sleep=lambda _: None, **kwargs)
        self.assertFalse(list(path.parent.glob(".transfer-*")))
        return updates

    def test_gui_range_network_updates_before_commit_exclude_probes_and_resume(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        receipt = self.root.parent / "model.json"
        with patch.object(download, "BUFFER_BYTES", 1):
            frames = self.gui_transfer(open_url=self.ranged, receipt=receipt)
        network = [f["net"] for f in frames]
        self.assertEqual(network, sorted(network))
        self.assertTrue(any(f["state"] == "download" and f["net"] == 1 and f["done"] <= 4
                            for f in frames))
        self.assertEqual(frames[-1], dict(scope="models", state="check", name="file.bin",
                                         index=1, count=1, done=16, total=16, net=12, session_net=12))
        # The receipt retains its original definition, including all three two-byte probes.
        self.assertEqual(json.loads(receipt.read_bytes())["totals"]["http_response_bytes"], 18)
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_gui_ffmpeg_counts_retries_but_not_preexisting_bytes(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:3])
        manifest = self.root.parent / "ffmpeg-upstream.json"
        manifest.write_bytes(b"{}")

        def interrupted(req, timeout):
            reply = self.ranged(req, timeout)
            if len(self.seen) == 1:
                return Reply(reply.read(2), 206, **reply.headers)
            return reply

        frames = self.gui_transfer(open_url=interrupted, manifest=manifest)
        self.assertTrue(all(f["scope"] == "ffmpeg" for f in frames))
        self.assertTrue(any(f["state"] == "download" and f["done"] == 3 and f["net"] == 0
                            for f in frames))
        self.assertTrue(any(f["state"] == "retry" and f["done"] == 5 and f["net"] == 2
                            for f in frames))
        self.assertEqual((frames[-1]["done"], frames[-1]["net"]), (16, 13))

    def test_gui_copy_follows_network_file_with_reset_counters(self):
        source = self.root.parent / "source"
        source.mkdir()
        local = dict(self.item, path="资源.bin")
        (source / local["path"]).write_bytes(self.body)
        with patch.object(download, "supports_source_link", return_value=False), \
                patch.object(download, "BUFFER_BYTES", 4):
            frames = self.gui_transfer(items=[self.item, local], source_root=source, open_url=self.ranged)
        self.assertTrue(all(f["count"] == 2 for f in frames))
        self.assertTrue(any(f["index"] == 1 and f["net"] == 16 for f in frames))
        self.assertTrue(any(f["state"] == "copy" and f["done"] == 4 for f in frames))
        self.assertTrue(all(f["net"] == 0 for f in frames if f["index"] == 2))
        self.assertTrue(all(f["session_net"] == 16 for f in frames if f["index"] == 2))
        self.assertEqual(frames[-1]["name"], "资源.bin")
        self.assertEqual((self.root / local["path"]).read_bytes(), self.body)

    def test_gui_snapshot_write_errors_are_nonfatal_and_never_change_receipts(self):
        marker = self.root.parent / "pause.requested"
        path = marker.with_name("transfer.json")
        path.mkdir()
        receipt = marker.with_name("proof.json")
        download.install(self.root, [self.item], pause_file=marker, receipt=receipt,
                         open_url=self.ranged, report=lambda _: None)
        self.assertEqual(json.loads(receipt.read_bytes())["status"], "completed")
        self.assertFalse(list(marker.parent.glob(".transfer-*")))
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_gui_limits_same_state_writes_and_flushes_transitions(self):
        marker = self.root.parent / "pause.requested"
        path = marker.with_name("transfer.json")
        ui = download.TransferProgress(marker, None, None)
        clock = Mock()
        clock.monotonic.side_effect = [0, 0.1, 0.2, 0.61, 0.62]
        with patch.object(download, "time", clock):
            ui.start(self.item, 1, 1)
            ui.update("download")
            ui.update(received=4)
            self.assertEqual(json.loads(path.read_bytes())["net"], 0)
            ui.update(received=4)
            self.assertEqual(json.loads(path.read_bytes())["net"], 8)
            ui.update("retry")
            self.assertEqual(json.loads(path.read_bytes())["state"], "retry")

    def test_no_gui_session_does_not_emit_progress_file(self):
        self.transfer(self.ranged)
        self.assertFalse((self.root.parent / "transfer.json").exists())

    def test_break_and_restart_resumes_verified_file_without_refetching_prefix(self):
        def interrupted(req, timeout):
            if self.seen:
                raise OSError("disconnected")
            reply = self.ranged(req, timeout)
            return Reply(reply.read(3), 206, **reply.headers)

        with self.assertRaises(OSError):
            self.transfer(interrupted)
        self.assertEqual(self.part.read_bytes(), self.body[:3])
        self.assertFalse(self.final.exists())
        self.assertEqual(download.inspect(self.root, [self.item])["remaining_download_bytes"], 13)
        self.transfer(self.ranged)
        self.assertEqual(self.seen, ["bytes=0-7", "bytes=3-10", "bytes=11-15"])
        self.assertEqual(self.final.read_bytes(), self.body)
        self.assertFalse(self.part.exists())
        self.transfer(lambda *_args, **_kwargs: self.fail("already verified"))

    def test_pause_during_inventory_stops_before_next_file(self):
        marker = Path(self.temp.name) / "pause.requested"
        seen = []

        def pause(message):
            seen.append(message)
            marker.touch()

        with self.assertRaises(download.DownloadPaused):
            download.install(self.root, [self.item, dict(self.item, path="next.bin")],
                             pause_file=marker, report=pause)
        self.assertEqual(len(seen), 1)

    def test_gui_pause_preserves_current_range_and_starts_new_receipt_on_resume(self):
        marker = Path(self.temp.name) / "pause.requested"
        receipt = marker.with_name("paused.json")
        def pause_during_range(req, timeout):
            response = self.ranged(req, timeout)
            read = response.read
            def read_and_pause(count):
                data = read(min(count, 3))
                marker.touch()
                return data
            response.read = read_and_pause
            return response
        with self.assertRaises(download.DownloadPaused):
            download.install(self.root, [self.item], pause_file=marker, receipt=receipt,
                             open_url=pause_during_range, block_size=8, report=lambda _: None)
        first = json.loads(receipt.read_bytes())
        self.assertEqual(first["status"], "paused")
        self.assertEqual(first["totals"]["http_response_bytes"], 3)
        self.assertEqual(self.part.read_bytes(), self.body[:3])
        self.assertFalse(self.final.exists())
        download.install(self.root, [self.item], pause_file=marker.with_name("new-session"),
                         receipt=marker.with_name("completed.json"), open_url=self.ranged,
                         block_size=8, report=lambda _: None)
        self.assertEqual(self.seen, ["bytes=0-7", "bytes=3-10", "bytes=11-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_wrong_range_preserves_good_partial_and_existing_target(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:3])
        self.final.write_bytes(b"existing incomplete bytes")
        def wrong(_req, timeout):
            return Reply(self.body[:8], 206, **{"Content-Range": "bytes 0-7/16"})
        with self.assertRaises(OSError):
            self.transfer(wrong)
        self.assertEqual(self.part.read_bytes(), self.body[:3])
        self.assertEqual(self.final.read_bytes(), b"existing incomplete bytes")

    def test_server_ignoring_range_restarts_full_response(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:3])
        self.transfer(lambda _req, timeout: Reply(self.body, 200, **{"Content-Length": "16"}))
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_corrupt_saved_prefix_recovers_after_final_hash(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(b"BAD")
        self.transfer(self.ranged)
        self.assertEqual(self.seen, ["bytes=3-10", "bytes=11-15", "bytes=0-7", "bytes=8-15"])
        self.assertEqual(self.final.read_bytes(), self.body)
        saved, = self.final.parent.glob("file.bin.part.invalid-*")
        self.assertEqual(saved.read_bytes(), b"BAD" + self.body[3:])

    def test_ffmpeg_incomplete_read_waits_through_outage_and_uses_last_received_offset(self):
        calls, waits = [], []

        def endpoint(req, timeout):
            calls.append(req.get_header("Range"))
            if len(calls) == 1:
                reply = self.ranged(req, timeout)
                reply.read = Mock(side_effect=http.client.IncompleteRead(self.body[:3], 5))
                return reply
            if len(calls) <= 8:
                raise TimeoutError("offline")
            return self.ranged(req, timeout)

        receipt = self.root.parent / "network.json"
        download.install(self.root, [self.item], receipt=receipt, open_url=endpoint,
                         block_size=8, report=lambda _: None, sleep=waits.append)
        stats = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual(calls, ["bytes=0-7"] + ["bytes=3-10"] * 8 + ["bytes=11-15"])
        self.assertEqual(stats["http_response_bytes"], 16)
        self.assertEqual(stats["download_written_bytes"], 16)
        self.assertGreaterEqual(sum(waits), 120)
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_real_http_chunked_early_eof_resumes_from_complete_payload_bytes(self):
        def interrupted(req, timeout):
            if self.seen:
                return self.ranged(req, timeout)
            self.seen.append(req.get_header("Range"))
            raw = (b"HTTP/1.1 206 Partial Content\r\nTransfer-Encoding: chunked\r\n"
                   b"Content-Range: bytes 0-7/16\r\n\r\n3\r\n012\r\n")
            response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *_: io.BytesIO(raw)))
            response.begin()
            return response

        self.transfer(interrupted)
        self.assertEqual(self.seen, ["bytes=0-7", "bytes=3-10", "bytes=11-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_process_exit_mid_transfer_resume_preserves_first_receipt(self):
        receipt = self.root.parent / "aborted.json"
        script = """
import io, json, os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
import download
def serve(request, timeout):
    if request.get_header("Range") != "bytes=0-7":
        os._exit(87)
    response = io.BytesIO(b"01234567")
    response.status = 206
    response.headers = {"Content-Range":"bytes 0-7/16"}
    return response
download.install(Path(sys.argv[1]), [json.loads(sys.argv[2])], open_url=serve, block_size=8,
                 receipt=Path(sys.argv[3]), report=lambda _: None)
"""
        result = subprocess.run([sys.executable, "-IBX", "utf8", "-c", script, str(self.root),
                                 json.dumps(self.item), str(receipt)], cwd=Path(download.__file__).parent,
                                timeout=10, capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 87, result.stderr)
        self.assertFalse(self.final.exists())
        self.assertEqual(self.part.read_bytes(), self.body[:8])
        original = receipt.read_bytes()
        self.assertEqual(json.loads(original)["status"], "running")
        self.transfer(self.ranged)
        self.assertEqual(receipt.read_bytes(), original)
        self.assertEqual(self.seen, ["bytes=8-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_non_range_replacement_of_bad_prefix_requires_complete_digest(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(b"BAD")
        self.transfer(lambda req, timeout: Reply(self.body, 200, **{"Content-Length": "16"}))
        self.assertEqual(self.final.read_bytes(), self.body)
        saved, = self.final.parent.glob("file.bin.part.invalid-*")
        self.assertEqual(saved.read_bytes(), b"BAD")

    def test_short_file_lock_retries_publication_without_refetch(self):
        replace = download.os.replace
        attempts = []

        def busy(source, dest):
            if dest == self.final:
                attempts.append(source)
                if len(attempts) == 1:
                    raise PermissionError("busy")
            replace(source, dest)

        with patch.object(download.os, "replace", busy), patch.object(download.time, "sleep") as wait:
            self.transfer(self.ranged)
        wait.assert_called_once()
        self.assertEqual(attempts, [self.part, self.part])
        self.assertEqual(self.seen, ["bytes=0-7", "bytes=8-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_network_wait_exits_on_pause_and_keeps_receipt(self):
        marker = self.root.parent / "pause"
        receipt = self.root.parent / "pause.json"
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 12:
                marker.touch()

        with self.assertRaises(download.DownloadPaused):
            download.install(self.root, [self.item], receipt=receipt, pause_file=marker,
                             open_url=Mock(side_effect=TimeoutError()), sleep=wait, report=lambda _: None)
        self.assertEqual(json.loads(receipt.read_bytes())["status"], "paused")
        self.assertEqual(waits, [1] * 12)

    def test_slow_network_switches_to_approved_peer_at_received_offset(self):
        self.item["mirrors"] = ["https://mirror.invalid/file"]
        calls = []
        clock = Mock()
        clock.monotonic.return_value = 0

        def endpoint(req, timeout):
            calls.append((req.host, req.get_header("Range")))
            reply = self.ranged(req, timeout)
            if req.host == "models.invalid":
                read = reply.read

                def slow(size):
                    clock.monotonic.return_value += 35
                    return read(min(2, size))
                reply.read = slow
            return reply

        with patch.object(download, "time", clock):
            self.transfer(endpoint)
        self.assertEqual(calls[1], ("mirror.invalid", "bytes=2-9"))
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_corrupt_download_never_overwrites_old_target(self):
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b"prior file")
        with self.assertRaises(ValueError):
            self.transfer(lambda _req, timeout: Reply(b"X" * 16, 200, **{"Content-Length": "16"}))
        self.assertEqual(self.final.read_bytes(), b"prior file")
        self.assertFalse(self.part.exists())

    def test_failure_switches_mirror_and_preserves_offset_and_source_on_later_ranges(self):
        self.item["mirrors"] = ["https://mirror.invalid/fixed/file"]
        calls = []
        def endpoint(req, timeout):
            calls.append((req.host, req.get_header("Range")))
            if req.host == "models.invalid":
                return Reply(self.body[:3], 206, **{"Content-Range": "bytes 0-7/16", "Content-Length": "8"})
            return self.ranged(req, timeout)
        self.transfer(endpoint)
        self.assertEqual(calls, [("models.invalid", "bytes=0-7"), ("mirror.invalid", "bytes=3-10"),
                                 ("mirror.invalid", "bytes=11-15")])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_full_hash_failure_retries_from_different_source(self):
        self.item["mirrors"] = ["https://mirror.invalid/fixed/file"]
        def endpoint(req, timeout):
            if req.host == "models.invalid":
                return Reply(b"x" * 16, 200, **{"Content-Length": "16"})
            return self.ranged(req, timeout)
        self.transfer(endpoint)
        self.assertEqual(self.seen, ["bytes=0-7", "bytes=8-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_receipt_measures_failed_transfer_and_resume_without_overwriting_prior_run(self):
        root = Path(self.temp.name)
        first, resumed = root / "first.json", root / "resumed.json"
        def interrupted(req, timeout):
            if self.seen:
                raise OSError("disconnected")
            reply = self.ranged(req, timeout)
            return Reply(reply.read(3), 206, **reply.headers)
        with self.assertRaises(OSError):
            download.install(self.root, [self.item], receipt=first, open_url=interrupted, block_size=8,
                             report=lambda _: None, sleep=lambda _: None)
        original = first.read_bytes()
        failed = json.loads(original)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["totals"]["http_response_bytes"], 3)
        self.assertEqual(failed["totals"]["download_written_bytes"], 3)
        self.assertEqual(failed["totals"]["newly_installed_bytes"], 0)
        with self.assertRaises(FileExistsError):
            download.install(self.root, [self.item], receipt=first, report=lambda _: None)
        download.install(self.root, [self.item], receipt=resumed, open_url=self.ranged, block_size=8,
                         report=lambda _: None, sleep=lambda _: None)
        proof = json.loads(resumed.read_bytes())
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(proof["status"], "completed")
        self.assertEqual(proof["totals"]["http_response_bytes"], 13)
        self.assertEqual(proof["totals"]["download_written_bytes"], 13)
        self.assertEqual(proof["totals"]["partial_reused_bytes"], 3)
        self.assertEqual(proof["totals"]["newly_installed_bytes"], 16)

    def test_http_receipt_includes_bad_download_and_replacement_payload(self):
        receipt = Path(self.temp.name) / "measured.json"
        self.item["mirrors"] = ["https://mirror.invalid/fixed/file"]
        def endpoint(req, timeout):
            if req.host == "models.invalid":
                return Reply(b"x" * 16, 200, **{"Content-Length": "16"})
            return self.ranged(req, timeout)
        download.install(self.root, [self.item], receipt=receipt, open_url=endpoint, block_size=8,
                         report=lambda _: None, sleep=lambda _: None)
        entry = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual((entry["http_requests"], entry["http_response_bytes"], entry["checksum_errors"]), (3, 32, 1))
        self.assertEqual((entry["download_written_bytes"], entry["newly_installed_bytes"]), (32, 16))

    def test_verified_source_installs_offline_and_existing_target_skips_network(self):
        source = Path(self.temp.name) / "source"
        candidate = source / self.item["path"]
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(self.body)
        plan = download.inspect(self.root, [self.item], source)
        self.assertEqual(plan["source_bytes"], len(self.body))
        self.assertEqual(plan["remaining_download_bytes"], 0)
        self.assertEqual(plan["required_additional_bytes"], 16 - plan["linkable_bytes"])
        download.install(self.root, [self.item], source, report=lambda _: None,
                         open_url=lambda *_args, **_kwargs: self.fail("source is verified"))
        self.assertEqual(self.final.read_bytes(), self.body)
        if plan["linkable_bytes"]:
            self.assertTrue(self.final.samefile(candidate))
        self.assertEqual(download.inspect(self.root, [self.item])["required_additional_bytes"], 0)

    def test_source_from_another_volume_or_readonly_media_is_copied(self):
        source = Path(self.temp.name) / "readonly"
        candidate = source / self.item["path"]
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(self.body)
        with patch.object(download, "supports_source_link", return_value=False):
            plan = download.inspect(self.root, [self.item], source)
            self.assertEqual((plan["linkable_bytes"], plan["required_additional_bytes"]), (0, 16))
            receipt = Path(self.temp.name) / "copy.json"
            download.install(self.root, [self.item], source, report=lambda _: None, receipt=receipt)
        measured = json.loads(receipt.read_bytes())["totals"]
        self.assertEqual((measured["copied_bytes"], measured["hardlinked_bytes"], measured["http_response_bytes"]),
                         (16, 0, 0))
        self.assertFalse(self.final.samefile(candidate))
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_prefer_later_link_skips_hashing_copy_only_source(self):
        media, cache = (Path(self.temp.name) / name for name in ("media", "cache"))
        for root in (media, cache):
            candidate = root / self.item["path"]
            candidate.parent.mkdir(parents=True)
            candidate.write_bytes(self.body)
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        def linkable(path, _directory):
            return path.is_relative_to(cache)

        # Exercise the selection policy even on hosts that forbid creating hard links.
        def mock_link(source, staged):
            staged.write_bytes(source.read_bytes())

        with patch.object(download, "supports_source_link", side_effect=linkable), \
                patch.object(download.os, "link", side_effect=mock_link) as link, \
                patch.object(download, "valid", wraps=download.valid) as verify:
            plan = download.inspect(self.root, [self.item], [media, cache])
            self.assertEqual((plan["linkable_bytes"], plan["required_additional_bytes"]), (16, 0))
            download.install(self.root, [self.item], [media, cache], report=lambda _: None,
                             open_url=lambda *_a, **_k: self.fail("unexpected request"))
        self.assertFalse(any(call.args[0].is_relative_to(media) for call in verify.call_args_list))
        link.assert_called_once()
        self.assertTrue(link.call_args.args[0].samefile(cache / self.item["path"]))
        self.assertEqual(self.final.read_bytes(), self.body)
        self.assertFalse(self.part.exists())

    def test_corrupt_linkable_source_falls_back_to_verified_copy_without_destroying_resume(self):
        media, cache = (Path(self.temp.name) / name for name in ("media", "cache"))
        for root, body in ((media, self.body), (cache, b"x" * 16)):
            candidate = root / self.item["path"]
            candidate.parent.mkdir(parents=True)
            candidate.write_bytes(body)
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        self.final.write_bytes(b"old")
        def linkable(path, _directory):
            return path.is_relative_to(cache)

        with patch.object(download, "supports_source_link", side_effect=linkable):
            plan = download.inspect(self.root, [self.item], [media, cache])
            self.assertEqual((plan["linkable_bytes"], plan["required_additional_bytes"]), (0, 16))
            with patch.object(download.shutil, "copyfile", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    download.install(self.root, [self.item], [media, cache], report=lambda _: None)
            self.assertEqual(self.part.read_bytes(), self.body[:4])
            self.assertEqual(self.final.read_bytes(), b"old")
            self.assertFalse(list(self.final.parent.glob(".ve-*")))
            download.install(self.root, [self.item], [media, cache], report=lambda _: None)
        self.assertEqual(self.final.read_bytes(), self.body)
        self.assertFalse(self.part.exists())

    def test_late_link_failure_never_makes_unbudgeted_copy_or_loses_partial(self):
        cache = Path(self.temp.name) / "cache"
        candidate = cache / self.item["path"]
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(self.body)
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        with patch.object(download, "supports_source_link", return_value=True), \
                patch.object(download.os, "link", side_effect=OSError("failed")), \
                patch.object(download.shutil, "copyfile") as copy:
            with self.assertRaisesRegex(OSError, "硬链接"):
                download.install(self.root, [self.item], cache, report=lambda _: None)
        copy.assert_not_called()
        self.assertEqual(self.part.read_bytes(), self.body[:4])
        self.assertFalse(self.final.exists())
        self.assertFalse(list(self.final.parent.glob(".ve-*")))

    def test_local_copy_changed_after_plan_preserves_existing_file_and_resume(self):
        cache = Path(self.temp.name) / "cache"
        candidate = cache / self.item["path"]
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(self.body)
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        self.final.write_bytes(b"old")

        def corrupt(_source, staged):
            staged.write_bytes(b"x" * 16)

        with patch.object(download, "supports_source_link", return_value=False), \
                patch.object(download.shutil, "copyfile", side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, "本地来源"):
                download.install(self.root, [self.item], cache, report=lambda _: None)
        self.assertEqual(self.part.read_bytes(), self.body[:4])
        self.assertEqual(self.final.read_bytes(), b"old")
        self.assertFalse(list(self.final.parent.glob(".ve-*")))

    def enable_segments(self):
        for key, value in (("MODEL_BLOCK", 4), ("PROBE_BYTES", 2)):
            change = patch.object(download, key, value)
            change.start()
            self.addCleanup(change.stop)
        self.item["mirrors"] = ["https://hf-mirror.com/mirror"]
        self.item["_ranges"] = dict(
            modelscope="https://modelscope.cn/models/pinned",
            sample=hashlib.sha256(self.body[:2]).hexdigest(),
            checks=b"".join(hashlib.sha256(self.body[i:i+4]).digest()[:16]
                            for i in range(0, len(self.body), 4)),
        )

    def test_real_pinned_index_matches_all_13_original_weights(self):
        directory = Path(download.__file__).parent
        files = download.read_manifest(directory / "models.json")
        self.assertEqual(len(files), 13)
        self.assertEqual(sum(x["bytes"] for x in files), 70776463775)
        self.assertEqual(sum(len(x["_ranges"]["checks"]) // 16 for x in files), 4228)
        domestic = [x for x in files if x["_ranges"]["modelscope"]]
        self.assertEqual(len(domestic), 10)
        self.assertEqual(sum(x["bytes"] for x in domestic), 52358001943)
        for item in domestic:
            self.assertRegex(item["_ranges"]["modelscope"], r"^https://modelscope\.cn/models/.+/resolve/[a-f0-9]{40}/")
        bad = self.root.parent / "bad-index.json"
        bad.write_bytes((directory / "download_ranges.json").read_bytes() + b" ")
        with self.assertRaises(ValueError):
            download.attach_ranges(files, download.MODEL_MANIFEST_SHA256, bad)
        with self.assertRaises(ValueError):
            download.attach_ranges(files, "0" * 64, directory / "download_ranges.json")

    def test_pinned_transfer_uses_verified_sample_and_fails_over_bad_data(self):
        self.enable_segments()
        receipt = self.root.parent / "ranges.json"
        calls = []

        def response(req, timeout):
            reply = self.ranged(req, timeout)
            if timeout == 35 and req.host != "modelscope.cn":
                return Reply(b"XX", 206, **reply.headers)
            if timeout != 35:
                calls.append(req.host)
                if req.host == "modelscope.cn":
                    return Reply(b"XXXX", 206, **reply.headers)
            return reply

        download.install(self.root, [self.item], receipt=receipt, open_url=response, report=lambda _: None,
                         sleep=lambda _: None)
        entry = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual(calls[0], "modelscope.cn")
        self.assertGreater(len(set(calls)), 1)
        self.assertEqual([r["ok"] for r in entry["probes"]], [True, False, False])
        self.assertEqual(entry["range_errors"], calls.count("modelscope.cn"))
        self.assertEqual(entry["download_written_bytes"], 16)
        self.assertEqual(entry["verified_blocks"], 4)
        self.assertEqual(entry["http_response_bytes"], 6 + len(calls) * 4)
        self.assertEqual(sum(entry["source_bytes"].values()), entry["http_response_bytes"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_pinned_transfer_reuses_valid_blocks_from_multiple_incomplete_local_sources_offline(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4] + b"X" * 4 + self.body[8:12])
        extra = self.root.parent / "old"
        old = extra / (self.item["path"] + ".part")
        old.parent.mkdir(parents=True)
        original = b"X" * 4 + self.body[4:8] + b"X" * 4 + self.body[12:]
        old.write_bytes(original)
        plan = download.inspect(self.root, [self.item], extra)
        self.assertEqual(plan["remaining_download_bytes"], 0)
        self.assertEqual(plan["required_additional_bytes"], 4)
        self.assertEqual(plan["source_bytes"], 8)
        self.assertEqual(plan["partial_bytes"], 8)
        receipt = self.root.parent / "local.json"
        download.install(self.root, [self.item], source_root=extra, receipt=receipt,
                         open_url=lambda *_a, **_k: self.fail("should not even probe"), report=lambda _: None)
        entry = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual((entry["http_requests"], entry["partial_reused_bytes"], entry["copied_bytes"]), (0, 8, 8))
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_offline_plan_skips_network_and_probe_limits_upstream_only(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4] + b"X" * 4 + self.body[8:])
        plan = download.inspect(self.root, [self.item])
        self.assertEqual(plan["remaining_download_bytes"], 4)
        probe = download.probe_plan([self.item], plan, upstream_only=True, open_url=self.ranged)
        self.assertTrue(probe["needed"])
        self.assertTrue(probe["available"])
        self.assertEqual([p["host"] for p in probe["probes"]], ["models.invalid"])
        self.assertEqual(self.seen, ["bytes=0-1"])
        probe = download.probe_plan([self.item], plan, open_url=Mock(side_effect=TimeoutError()))
        self.assertFalse(probe["available"])
        self.assertEqual(len(probe["probes"]), 3)
        self.final.write_bytes(self.body)
        plan = download.inspect(self.root, [self.item])
        probe = download.probe_plan([self.item], plan, open_url=Mock(side_effect=AssertionError()))
        self.assertFalse(probe["needed"])

    def test_media_network_gate_handles_outage_failure_and_local_reuse(self):
        plan = download.inspect(self.root, [self.item])
        sleeps = []

        def gate(opener):
            with patch.object(sys, "stderr", io.StringIO()):
                return download.probe_plan([self.item], plan, open_url=opener, require_network=True,
                                           sleep=sleeps.append)

        endpoint = Mock(side_effect=[TimeoutError(), TimeoutError(),
                                     Reply(b"0", 206, **{"Content-Range": "bytes 0-0/16"})])
        success = gate(endpoint)
        self.assertTrue(success["available"])
        self.assertEqual(success["attempts"], 3)
        self.assertEqual(sum(sleeps), 3)
        self.assertEqual(endpoint.call_args.args[0].get_header("Range"), "bytes=0-0")
        sleeps.clear()
        failed = gate(Mock(side_effect=TimeoutError()))
        self.assertFalse(failed["available"])
        self.assertEqual(sum(sleeps), 600)
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body)
        plan = download.inspect(self.root, [self.item])
        self.assertFalse(gate(Mock(side_effect=AssertionError()))["needed"])

    def test_pinned_incomplete_read_reuses_saved_bytes_from_response(self):
        self.enable_segments()

        def endpoint(req, timeout):
            reply = self.ranged(req, timeout)
            if req.get_header("Range") == "bytes=0-3":
                reply.read = Mock(side_effect=http.client.IncompleteRead(self.body[:2], 2))
            return reply

        download.install(self.root, [self.item], upstream_only=True, open_url=endpoint,
                         sleep=lambda _: None, report=lambda _: None)
        self.assertCountEqual(self.seen, ["bytes=0-3", "bytes=2-3", "bytes=4-7", "bytes=8-11", "bytes=12-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_pinned_non_range_server_validates_blocks_before_assembling_file(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:6])

        def full(req, timeout):
            self.seen.append(req.get_header("Range"))
            return Reply(self.body, 200, **{"Content-Length": "16"})

        download.install(self.root, [self.item], upstream_only=True, open_url=full,
                         sleep=lambda _: None, report=lambda _: None)
        self.assertEqual(self.seen.count(None), 1)
        self.assertEqual(self.final.read_bytes(), self.body)
        self.assertFalse(self.part.exists())

    def test_pinned_non_range_corruption_does_not_publish_or_destroy_good_prefix(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:6])
        self.final.write_bytes(b"prior")

        def full(req, timeout):
            return Reply(self.body[:4] + b"x" * 12, 200, **{"Content-Length": "16"})

        with self.assertRaisesRegex(ValueError, "分段"):
            download.install(self.root, [self.item], upstream_only=True, open_url=full,
                             sleep=lambda _: None, report=lambda _: None)
        self.assertEqual(self.part.read_bytes(), self.body[:6])
        self.assertEqual(self.final.read_bytes(), b"prior")

    def test_pinned_range_conflict_preserves_prefix_and_old_target(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:6])
        self.final.write_bytes(b"older")
        for wrong in ("ignore", "shift", "downgrade", "compress", "extra", "short"):
            def endpoint(req, timeout):
                reply = self.ranged(req, timeout)
                if wrong == "ignore":
                    return Reply(self.body, 200)
                if wrong == "shift":
                    reply.headers["Content-Range"] = "bytes 1-2/42"
                if wrong == "downgrade":
                    reply.url = "http://mirror.invalid/unsafe"
                if wrong == "compress":
                    reply.headers["Content-Encoding"] = "gzip"
                if wrong == "extra":
                    return Reply(reply.read() + b"!", 206, **reply.headers)
                if wrong == "short":
                    return Reply(b"", 206, **reply.headers)
                return reply

            with self.subTest(wrong=wrong), self.assertRaises(OSError):
                self.transfer(endpoint)
            self.assertEqual(self.part.read_bytes(), self.body[:6])
            self.assertEqual(self.final.read_bytes(), b"older")
        self.transfer(self.ranged)
        self.assertIn("bytes=6-7", self.seen)
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_pause_and_resume_preserves_ordered_committed_bytes_and_upstream_option(self):
        self.enable_segments()
        marker = self.root.parent / "pause"
        receipt = self.root.parent / "paused.json"
        source = self.root.parent / "source"
        old = source / self.item["path"]
        old.parent.mkdir(parents=True)
        old.write_bytes(self.body)

        def pause(msg):
            if "1/4" in msg:
                marker.touch()

        def upstream(req, timeout):
            self.assertEqual(req.host, "models.invalid")
            return self.ranged(req, timeout)

        with self.assertRaises(download.DownloadPaused):
            download.install(self.root, [self.item], source_root=source, upstream_only=True, receipt=receipt,
                             pause_file=marker, open_url=upstream, report=pause)
        self.assertEqual(json.loads(receipt.read_bytes())["status"], "paused")
        self.assertEqual(self.part.read_bytes(), self.body[:4])
        self.seen.clear()
        download.install(self.root, [self.item], upstream_only=True, open_url=upstream, report=lambda _: None)
        self.assertCountEqual(self.seen, ["bytes=4-7", "bytes=8-11", "bytes=12-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_pinned_transfer_still_requires_full_sha256_and_preserves_existing_target(self):
        self.enable_segments()
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b"old")
        self.item["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.transfer(self.ranged)
        self.assertEqual(self.final.read_bytes(), b"old")
        self.assertEqual(self.part.read_bytes(), self.body)

    def test_pinned_transfer_repairs_middle_damage_without_redownloading_tail(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4] + b"XXXX" + self.body[8:])
        download.install(self.root, [self.item], upstream_only=True, open_url=self.ranged, report=lambda _: None)
        self.assertEqual(self.seen, ["bytes=4-7"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_model_final_check_repairs_only_block_damaged_after_write(self):
        self.enable_segments()
        receipt = self.root.parent / "disk.json"
        damaged = False

        def damage_once(message):
            nonlocal damaged
            if "4/4" in message and not damaged:
                damaged = True
                with self.part.open("r+b") as file:
                    file.seek(4)
                    file.write(b"XXXX")

        download.install(self.root, [self.item], upstream_only=True, open_url=self.ranged,
                         receipt=receipt, report=damage_once)
        self.assertTrue(damaged)
        self.assertCountEqual(self.seen, ["bytes=0-3", "bytes=4-7", "bytes=4-7", "bytes=8-11", "bytes=12-15"])
        stats = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual(stats["checksum_errors"], 1)
        self.assertEqual(stats["verified_blocks"], 4)
        self.assertEqual(stats["partial_reused_bytes"], 0)
        self.assertEqual(stats["download_written_bytes"], 20)
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_incomplete_shared_part_is_not_modified(self):
        self.enable_segments()
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        # Exercise the guard even in restricted environments where os.link is blocked.
        from os import stat_result
        info = list(self.part.stat())
        info[3] = 2  # st_nlink
        original = Path.stat

        def linked(path, *args, **kwargs):
            if path == self.part:
                return stat_result(info)
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", linked), self.assertRaisesRegex(ValueError, "共享文件"):
            self.transfer(self.ranged)
        self.assertEqual(self.part.read_bytes(), self.body[:4])
        self.assertEqual(self.seen, [])

    def test_four_parallel_workers_commit_a_contiguous_file(self):
        self.enable_segments()
        workers = threading.Barrier(4, timeout=5)

        def synchronized(req, timeout):
            workers.wait()
            return self.ranged(req, timeout)

        download.install(self.root, [self.item], upstream_only=True, open_url=synchronized, report=lambda _: None)
        self.assertCountEqual(self.seen, ["bytes=0-3", "bytes=4-7", "bytes=8-11", "bytes=12-15"])
        self.assertEqual(self.final.read_bytes(), self.body)

    def test_oversized_part_remains_available_for_recovery(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body + b"oversized")
        with self.assertRaises(ValueError):
            self.transfer(self.ranged)
        self.assertEqual(self.part.read_bytes(), self.body + b"oversized")
        self.assertEqual(self.seen, [])

    def test_nonrange_response_does_not_replace_disagreeing_existing_prefix(self):
        self.part.parent.mkdir(parents=True)
        self.part.write_bytes(self.body[:4])
        with self.assertRaises(OSError):
            self.transfer(lambda _req, timeout: Reply(b"x" * 16, 200, **{"Content-Length": "16"}))
        self.assertEqual(self.part.read_bytes(), self.body[:4])

    def test_manifest_rejects_path_escape_and_case_collisions(self):
        manifest = Path(self.temp.name) / "models.json"
        for name in ["../weights", "x/../../x", "C:/test", "x:y", "con", "x.", "other\\name"]:
            manifest.write_text(json.dumps({"schema": 1, "files": [dict(self.item, path=name)]}))
            with self.assertRaises(ValueError):
                download.read_manifest(manifest)
        manifest.write_text(json.dumps({"schema": 1, "files": [self.item, dict(self.item, path="MODEL/FILE.BIN")]}))
        with self.assertRaises(ValueError):
            download.read_manifest(manifest)


if __name__ == "__main__":
    unittest.main()
