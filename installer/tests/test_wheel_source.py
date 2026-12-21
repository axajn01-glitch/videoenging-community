"""Offline tests. No vendor packages, service, user settings or network required."""
import base64
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

p = Path(__file__).resolve().with_name("wheel_source.py")
if not p.is_file():
    p = p.parent.parent / "direct" / p.name
spec = importlib.util.spec_from_file_location("wheel_source", p)
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def row(path, blob):
    sha = base64.urlsafe_b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return path, "sha256=" + sha, str(len(blob))


class FakeResponse(io.BytesIO):
    def __init__(self, data, url, start=0):
        super().__init__(data[start:])
        self.url = url
        self.status = 206 if start else 200
        self.headers = {"Content-Length": str(len(data) - start),
                        "Content-Range": f"bytes {start}-{len(data)-1}/{len(data)}"}

    def geturl(self):
        return self.url


class DirectWheels(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.stage = self.base / "runtime"
        self.downloads = self.base / "downloads"
        self.downloads.mkdir()
        self.folder = "python/test"
        self.record = "example-1.dist-info/RECORD"
        self.meta = "example-1.dist-info/METADATA"
        self.payload = {"example/empty.txt": b"", "example/sample.txt": b"sample",
                        self.meta: b"Name: example\nVersion: 1\n"}
        rows = [row(path, value) for path, value in self.payload.items()] + [(self.record, "", "")]
        refs = [list(row("example-1.dist-info/INSTALLER", b"uv"))]
        self.installed = w._csv_bytes(rows + refs)
        self.path = self.downloads / "example-1-py3-none-any.whl"
        with zipfile.ZipFile(self.path, "w") as archive:
            for key, blob in self.payload.items():
                archive.writestr(key, blob)
            archive.writestr(self.record, w._csv_bytes(rows))
        result = dict(self.payload)
        result[self.record] = self.installed
        count = len(result)
        total = sum(map(len, result.values()))
        self.wheel = {"name": "example", "version": "1", "group": "test",
                      "url": f"https://files.pythonhosted.org/packages/{self.path.name}",
                      "sha256": w._digest(self.path), "files": count, "bytes": total,
                      "metadata_sha256": digest(self.payload[self.meta]), "references": refs,
                      "dist_info": "example-1.dist-info", "record_bytes": len(self.installed),
                      "record_sha256": digest(self.installed), "backslash": False}
        group_hash = hashlib.sha256()
        for key, value in sorted(result.items()):
            group_hash.update((self.folder + "/" + key).encode() + b"\0" + hashlib.sha256(value).digest())
        self.group = {"root": self.folder, "files": count, "bytes": total, "sha256": group_hash.hexdigest()}
        self.plan = {"groups": {"test": self.group}, "wheels": [self.wheel]}

    def install(self):
        with patch.object(w, "read_lock", return_value=self.plan), patch.object(w._Official, "redirect_request", side_effect=AssertionError):
            return w.install_wheels(self.stage, self.downloads, report=lambda _: None, offline=True)

    def test_real_inventory(self):
        data = w.read_lock()
        self.assertEqual(len({x["sha256"] for x in data["wheels"]}), 75)
        self.assertEqual(sum(x["files"] for x in data["wheels"]), 56896)
        self.assertEqual(sum(x["bytes"] for x in data["wheels"]), 8946840691)
        self.assertEqual(sum(x["url"].startswith("https://files.pythonhosted.org/") for x in data["wheels"]), 69)
        self.assertEqual(set(data["groups"]["cu130"]["excluded_generated"]),
                         {"bin/torchrun.exe", "bin/torchfrtrace.exe"})

    def test_cached_offline_install_and_preservation(self):
        self.stage.mkdir()
        (self.stage / "other.txt").write_bytes(b"untouched")
        self.assertEqual(self.install()["test"]["sha256"], self.group["sha256"])
        self.assertEqual((self.stage / self.folder / self.record).read_bytes(), self.installed)
        self.assertEqual((self.stage / "other.txt").read_bytes(), b"untouched")
        with self.assertRaises(ValueError):
            self.install()

    def test_group_changes(self):
        self.group["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Unqualified runtime group"):
            self.install()

    def test_cached_hash_fails_closed(self):
        self.path.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "mismatched cached wheel"):
            self.install()
        self.assertEqual(self.path.read_bytes(), b"invalid")

    def test_offline_restart_between_hash_and_rename(self):
        part = self.downloads / (self.wheel["sha256"] + ".part")
        self.path.rename(part)
        original = part.read_bytes()
        with patch.object(w.urllib.request, "build_opener") as opener:
            part.write_bytes(original[:-1])
            with self.assertRaises(FileNotFoundError):
                w._fetch(self.wheel, self.downloads, True, opener)
            self.assertEqual(part.read_bytes(), original[:-1])
            part.write_bytes(original)
            self.assertEqual(self.install()["test"]["sha256"], self.group["sha256"])
            self.assertEqual(self.path.read_bytes(), original)
            self.assertFalse(part.exists())
            opener.return_value.open.assert_not_called()

    def test_bad_content_length_preserves_partial(self):
        part = self.downloads / "test.part"
        part.write_bytes(b"abcde")
        with patch("urllib.request.OpenerDirector") as opener:
            response = FakeResponse(b"abcdefgh", self.wheel["url"], 5)
            response.headers["Content-Length"] = "2"
            opener.open.return_value = response
            with self.assertRaisesRegex(ValueError, "range"):
                w._transfer(self.wheel, part, opener)
        self.assertEqual(part.read_bytes(), b"abcde")

    def test_cached_wheel_through_isolated_slot_commit(self):
        with patch.object(sys, "path", [str(p.parent), *sys.path]):
            import direct_runtime as dr
        slot = self.base / "隔离 slot"
        state = slot / "state"
        state.mkdir(parents=True)
        previous = self.base / "untouched.txt"
        previous.write_bytes(b"keep")
        valid = self.path.read_bytes()
        self.path.write_bytes(b"bad")
        def deploy():
            return dr.promote(slot / "cache", self.downloads, self.plan["groups"],
                              "a" * 64, True, lambda _: None)
        with patch.object(dr.wheels, "read_lock", return_value=self.plan), \
                patch.object(dr.wheels.urllib.request, "build_opener") as opener:
            with self.assertRaisesRegex(ValueError, "mismatched cached wheel"):
                deploy()
            # The bound plan is resumable, but a failed member cannot certify a group.
            self.assertEqual([p.name for p in state.rglob("*") if p.is_file()], ["plan.json"])
            self.assertFalse((state / "wheels-ready.json").exists())
            self.assertFalse((slot / "cache").exists())
            self.path.write_bytes(valid)
            self.assertEqual(deploy()["test"]["sha256"], self.group["sha256"])
            self.assertEqual((slot / "cache" / self.folder / self.record).read_bytes(), self.installed)
            self.assertEqual(deploy()["test"]["sha256"], self.group["sha256"])
            self.assertEqual(previous.read_bytes(), b"keep")
            opener.return_value.open.assert_not_called()

    def test_record_hash(self):
        self.wheel["record_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "not the qualified"):
            self.install()
        self.assertEqual(list((self.stage / self.folder).iterdir()), [])

    def test_member_hash(self):
        with zipfile.ZipFile(self.path) as z:
            records = z.read(self.record)
        with zipfile.ZipFile(self.path, "w") as z:
            self.payload["example/sample.txt"] = b"change"
            for path, blob in self.payload.items():
                z.writestr(path, blob)
            z.writestr(self.record, records)
        self.wheel["sha256"] = w._digest(self.path)
        with self.assertRaisesRegex(ValueError, "member SHA-256"):
            self.install()

    def test_unlisted_and_traversal(self):
        for bad in ("../outside", "C:/test", "extra.exe", "EXAMPLE/EMPTY.TXT", "example/nul.txt", "stream:file"):
            with self.subTest(bad=bad):
                data = io.BytesIO(self.path.read_bytes())
                with zipfile.ZipFile(data, "a") as archive:
                    archive.writestr(bad, b"")
                with zipfile.ZipFile(data) as archive, self.assertRaises(ValueError):
                    w._plan(archive, self.wheel)
        self.assertFalse((self.base / "outside").exists())

    def test_redirect_boundaries(self):
        for url in ("http://files.pythonhosted.org/x.whl", "https://bad.invalid/x.whl",
                    "https://files.pythonhosted.org@bad.invalid/x.whl",
                    "https://files.pythonhosted.org/%2E%2E%2Fx.whl"):
            with self.assertRaises(ValueError):
                w._filename(url)

    def test_resume_and_range_fallback(self):
        for start in (5, 0):
            part = self.downloads / "test.part"
            part.write_bytes(b"abcde")
            with patch("urllib.request.OpenerDirector") as opener:
                opener.open.return_value = FakeResponse(b"abcdefgh", self.wheel["url"], start)
                w._transfer(self.wheel, part, opener)
                self.assertEqual(opener.open.call_args.args[0].get_header("Range"), "bytes=5-")
            self.assertEqual(part.read_bytes(), b"abcdefgh")

    def test_bad_range_preserves_partial(self):
        part = self.downloads / "test.part"
        part.write_bytes(b"abcde")
        with patch("urllib.request.OpenerDirector") as opener:
            opener.open.return_value = FakeResponse(b"abcdefgh", self.wheel["url"], 4)
            with self.assertRaisesRegex(ValueError, "Mismatched HTTP range"):
                w._transfer(self.wheel, part, opener)
        self.assertEqual(part.read_bytes(), b"abcde")

    def test_segment_plan_resume_and_final_sha(self):
        data = self.path.read_bytes()
        self.path.unlink()
        size = 97
        part = self.downloads / (self.wheel["sha256"] + ".part")
        part.write_bytes(data[:10])
        responses, expected = [], []
        for offset in range(10, len(data), size):
            end = min(len(data), offset + size)
            stream = io.BytesIO(data[offset:end])
            stream.geturl = lambda: self.wheel["url"]
            stream.status = 206
            stream.headers = {"Content-Range": f"bytes {offset}-{end-1}/{len(data)}",
                              "Content-Length": str(end-offset)}
            responses.append(stream)
            expected.append(f"bytes={offset}-{offset + size - 1}")
        opener = Mock()
        opener.open.side_effect = responses
        with patch.object(w, "SEGMENT", size):
            self.assertEqual(w._fetch(self.wheel, self.downloads, False, opener), self.path)
        self.assertEqual([call.args[0].get_header("Range") for call in opener.open.call_args_list], expected)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertFalse(part.exists())

    def test_rank_official_torch_hosts_and_switch_after_failure(self):
        data = self.path.read_bytes()
        self.path.unlink()
        wheel = dict(self.wheel, index="https://download.pytorch.org/whl/cu128/torch/",
                     url="https://download-r2.pytorch.org/whl/cu128/" + self.path.name)
        primary, alternate = w._sources(wheel)
        self.assertEqual(alternate, primary.replace("download-r2", "download"))
        self.assertEqual(w._sources(self.wheel), [self.wheel["url"]])
        opener = Mock()
        opener.open.side_effect = [FakeResponse(data, primary), FakeResponse(data, alternate),
                                   w.urllib.error.HTTPError(alternate, 404, "", {}, None),
                                   FakeResponse(data, primary)]
        with patch.object(w.time, "monotonic", side_effect=[0, 1, 2, 2.1]):
            ranking = w._probe_sources([wheel], self.downloads, opener, None)
        with patch.object(w.time, "sleep"):
            w._fetch(wheel, self.downloads, False, opener, ranking=ranking)
        self.assertEqual([c.args[0].full_url for c in opener.open.call_args_list],
                         [primary, alternate, alternate, primary])
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(w._probe_sources([wheel], self.downloads, opener, None), {})

    def test_slow_transfer_reconnects_at_verified_offset_once(self):
        self.path.unlink()
        raw = b"abcdefgh"
        item = dict(self.wheel, sha256=digest(raw))
        first = FakeResponse(raw[:3], item["url"])
        first.headers["Content-Length"] = str(len(raw))
        opener = Mock()
        opener.open.side_effect = [first, FakeResponse(raw, item["url"], 3)]
        with patch.object(w.time, "monotonic", side_effect=[0, 31, 32, 120]), \
                patch.object(w.time, "sleep") as sleep:
            w._fetch(item, self.downloads, False, opener)
        sleep.assert_called_once_with(1)
        self.assertEqual(opener.open.call_args.args[0].get_header("Range"), "bytes=3-")
        self.assertEqual(self.path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
