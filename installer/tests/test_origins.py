"""Read-only direct source lock verification. Run against a qualified local archive."""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'direct'))
import origins as o


class Origins(unittest.TestCase):
    def test_offline_completed_partial_requires_a_matching_pin(self):
        raw = b"verified upstream"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t)
            part = downloads / "fixture.zip.part"
            part.write_bytes(b"x" * len(raw))
            with self.assertRaises((ValueError, FileNotFoundError)):
                o._acquire(downloads, item, False)
            self.assertEqual(part.read_bytes(), b"x" * len(raw))
            part.write_bytes(raw)
            target = o._acquire(downloads, item, False)
            self.assertEqual(target.read_bytes(), raw)
            self.assertFalse(part.exists())
            opener.assert_not_called()

    def test_malformed_range_does_not_append_to_partial(self):
        raw = b"abcdefgh"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            headers = ("bytes 3-nonsense", "bytes 3-5/8", "bytes 3-7/10", "bytes 3-8/9")
            for number, header in enumerate(headers):
                with self.subTest(header=header):
                    downloads = Path(t) / str(number)
                    downloads.mkdir()
                    part = downloads / "fixture.zip.part"
                    part.write_bytes(raw[:3])
                    response = io.BytesIO(raw[3:])
                    response.status = 206
                    response.headers = {"Content-Range": header}
                    response.geturl = lambda: item["url"]
                    opener.return_value.open.return_value = response
                    with self.assertRaisesRegex(ValueError, "Range"):
                        o._acquire(downloads, item, True)
                    self.assertEqual(part.read_bytes(), raw[:3])
                    self.assertFalse((downloads / "fixture.zip").exists())

    def test_short_response_resumes_from_received_bytes(self):
        raw = b"abcdefgh"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t)
            short = io.BytesIO(raw[:3])
            short.status = 200
            short.headers = {"Content-Length": "8"}
            remaining = io.BytesIO(raw[3:])
            remaining.status = 206
            remaining.headers = {"Content-Range": "bytes 3-7/8", "Content-Length": "5"}
            short.geturl = remaining.geturl = lambda: item["url"]
            opener.return_value.open.side_effect = [short, remaining]
            with self.assertRaises((ValueError, OSError)):
                o._acquire(downloads, item, True)
            self.assertFalse((downloads / "fixture.zip").exists())
            self.assertEqual((downloads / "fixture.zip.part").read_bytes(), raw[:3])
            self.assertEqual(o._acquire(downloads, item, True).read_bytes(), raw)
            self.assertEqual(opener.return_value.open.call_args.args[0].get_header("Range"), "bytes=3-")

    def test_preexisting_conflict_blocks_whole_group(self):
        rows = [("first.txt", b"first"), ("second.txt", b"second")]
        fingerprint = hashlib.sha256()
        for name, data in rows:
            fingerprint.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        spec = {"lock": {"files": 2, "bytes": 11, "sha256": fingerprint.hexdigest()}}
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, fixture=spec):
            root = Path(t)
            conflict = root / "second.txt"
            conflict.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "Unexpected existing"):
                o._publish(root, "fixture", rows)
            self.assertEqual(conflict.read_bytes(), b"keep")
            self.assertFalse((root / "first.txt").exists())

    def test_denied_source_rename_preserves_cache(self):
        row = ("source.py", b"inert")
        digest = hashlib.sha256(b"source.py\0" + hashlib.sha256(row[1]).digest()).hexdigest()
        spec = {"lock": {"files": 1, "bytes": len(row[1]), "sha256": digest}}
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, fixture=spec):
            root = Path(t)
            with patch.object(Path, "rename", side_effect=PermissionError("access denied")):
                with self.assertRaises(PermissionError):
                    o._publish(root, "fixture", [row])
            self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(os.environ.get("VIDEOENGING_COMPONENT_ARCHIVE"),
                         "Optional local runtime.zip for the 22-member ClipProj projection")
    def test_locked_clipproj_local_projection(self):
        # Source members are real. The ZIP wrapper and resumed HTTPS response are fixtures.
        group = "ComfyUI-ClipProj"
        item = next(s for s in o.META["sources"] if s["name"] == group)
        cfg = o.TARGETS[group]
        stream = io.BytesIO()
        with zipfile.ZipFile(os.environ["VIDEOENGING_COMPONENT_ARCHIVE"]) as legacy, \
                zipfile.ZipFile(stream, "w") as wrapper:
            for rel in cfg["files"]:
                info = legacy.getinfo(cfg["base"] + rel)
                self.assertLessEqual(info.file_size, cfg["lock"]["bytes"])
                wrapper.writestr("fixture/" + rel, legacy.read(info))
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t) / "下载 cache"
            downloads.mkdir()
            root = Path(t) / "候选 slot"
            filename = f'{group}-{item["ref"]}.zip'
            part = downloads / (filename + ".part")
            part.write_bytes(raw[:16])
            response = io.BytesIO(raw[16:])
            response.status = 206
            response.headers = {"Content-Range": f"bytes 16-{len(raw)-1}/{len(raw)}"}
            response.geturl = lambda: item["url"]
            opener.return_value.open.return_value = response
            source = o._acquire(downloads, item, True)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Range"), "bytes=16-")
            self.assertEqual(o._acquire(downloads, item, False), source)
            opener.return_value.open.assert_called_once()
            rows = list(o._zip_members(source, group))
            name, data = rows[-1]
            damaged = (name, bytes([data[0] ^ 1]) + data[1:])
            with self.assertRaisesRegex(ValueError, "differs"):
                o._publish(root, group, rows[:-1] + [damaged])
            self.assertFalse(root.exists())
            o._publish(root, group, rows)
            before = {name: (root / name).stat().st_mtime_ns for name, _ in rows}
            o._publish(root, group, rows)
            self.assertEqual(before, {name: (root / name).stat().st_mtime_ns for name, _ in rows})
            self.assertEqual(o._digest(o._on_disk(root, group), group), cfg["lock"])

    def test_bad_source(self):
        for remote in ["http://github.com/x", "https://github.com:433/x",
                       "https://user@github.com/a", "https://github.com.evil.test/x"]:
            with self.assertRaises(ValueError):
                o._url_ok(remote)
        for item in [*o.META["sources"], o.META["llama"], o.META["cpython"]]:
            self.assertEqual(o._url_ok(item["url"]), item["url"])

    def test_reject_path_escape(self):
        for name in ["../file", "C:temp", "test\\file", "con.txt", "/test", "file:stream"]:
            with self.assertRaises(ValueError):
                o._path(Path.cwd(), name)

    def test_no_online_fallback(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            base = Path(t)
            with self.assertRaises(FileNotFoundError):
                o.prepare(base / "root", base / "downloads", python_only=True)
            opener.assert_not_called()
            with self.assertRaises(ValueError):
                o.prepare(base / "root", base / "root/downloads", python_only=True)

    def test_forged_archive(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            base = Path(t)
            test = {"url": "https://github.com/fixture.zip", "bytes": 3, "sha256": "0" * 64}
            (base / "fixture.zip").write_bytes(b"abc")
            with self.assertRaises(ValueError):
                o._acquire(base, test, True)
            opener.assert_not_called()

    def test_corrupt_group_unpublished(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ValueError):
                o._publish(Path(t), "cpython", [("python.exe", b"payload")])
            self.assertEqual([], list(Path(t).iterdir()))

    def test_ambiguous_archive(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("first/llama.dll", b"first")
            z.writestr("second/llama.dll", b"second")
        with self.assertRaisesRegex(ValueError, "Unexpected upstream ZIP entry"):
            list(o._zip_members(stream, o.LLAMA))

    def test_local_crt_shadowing(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "_system_vc") as vc:
            root = Path(t) / "root"
            conflict = root / o._members(o.VC)[0]
            conflict.parent.mkdir(parents=True)
            conflict.write_text("different", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                o.prepare(root, Path(t) / "downloads")
            vc.assert_not_called()

    def test_paths_and_locks(self):
        o._check_lock()
        all_paths = [path for group in o.TARGETS for path in o._members(group)]
        self.assertEqual(6354, len(all_paths))
        self.assertEqual(len(all_paths), len(set(path.casefold() for path in all_paths)))

    @unittest.skipUnless(os.environ.get("VIDEOENGING_ORIGIN_ARCHIVE"), "Optional qualified runtime")
    def test_enrolled_archive(self):
        with zipfile.ZipFile(os.environ["VIDEOENGING_ORIGIN_ARCHIVE"]) as bundle:
            for name, info in o.TARGETS.items():
                rows = ((n, bundle.read(n)) for n in o._members(name))
                self.assertEqual(info["lock"], o._digest(rows, name))


if __name__ == "__main__":
    unittest.main()
