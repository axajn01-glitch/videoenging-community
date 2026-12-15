"""Exercise resume and publication at the install boundary without fetching model weights."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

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
        receipt = self.root.parent / "local.json"
        download.install(self.root, [self.item], source_root=extra, receipt=receipt,
                         open_url=lambda *_a, **_k: self.fail("should not even probe"), report=lambda _: None)
        entry = json.loads(receipt.read_bytes())["files"][0]
        self.assertEqual((entry["http_requests"], entry["partial_reused_bytes"], entry["copied_bytes"]), (0, 8, 8))
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(self.final.read_bytes(), self.body)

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
