import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile


INSTALLER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INSTALLER))
import ffmpeg_upstream


class MediaToolsInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.zpath = self.root / "artifacts.zip"
        self.payload = b"verified test file"
        with zipfile.ZipFile(self.zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("publisher/ffmpeg.exe", self.payload)
        self.dest = self.root / "bin/ffmpeg.exe"
        self.spec = {
            "files": [dict(path=self.zpath.name, bytes=self.zpath.stat().st_size,
                           sha256=hashlib.sha256(self.zpath.read_bytes()).hexdigest())],
            "installed_files": [dict(member="publisher/ffmpeg.exe", path="bin/ffmpeg.exe",
                                     bytes=len(self.payload), sha256=hashlib.sha256(self.payload).hexdigest())]
        }

    def test_setup_and_repair_keep_valid_files_and_reject_bad_archive(self):
        self.assertTrue(ffmpeg_upstream.setup(self.root, self.spec))
        self.assertTrue(ffmpeg_upstream.setup(self.root, self.spec, verify_only=True))
        self.dest.write_bytes(b"partial")
        self.assertFalse(ffmpeg_upstream.setup(self.root, self.spec, verify_only=True))
        self.assertTrue(ffmpeg_upstream.setup(self.root, self.spec))
        self.assertEqual(self.dest.read_bytes(), self.payload)
        self.zpath.write_bytes(b"wrong archive")
        self.dest.write_bytes(b"partial")
        with self.assertRaises(ValueError):
            ffmpeg_upstream.setup(self.root, self.spec)
        self.assertEqual(self.dest.read_bytes(), b"partial")

    def test_verified_previous_slot_can_share_and_recover_from_unavailable_links(self):
        versions = self.root / "versions"
        old = versions / ("a" * 24) / "cache"
        new = versions / ("b" * 24) / "cache"
        child = "bin/ffmpeg.exe"
        (old / child).parent.mkdir(parents=True)
        (old / child).write_bytes(self.payload)
        self.assertTrue(ffmpeg_upstream.setup(new, self.spec, source_root=old, share_installed=True))
        probe = old / "link-probe"
        try:
            os.link(old / child, probe)
        except OSError:
            self.assertFalse((old / child).samefile(new / child))
            self.assertEqual((new / child).read_bytes(), self.payload)
        else:
            probe.unlink()
            self.assertTrue((old / child).samefile(new / child))
        (new / child).unlink()
        self.assertEqual((old / child).read_bytes(), self.payload)
        with patch.object(ffmpeg_upstream.os, "link", side_effect=OSError("not supported")):
            self.assertTrue(ffmpeg_upstream.setup(new, self.spec, source_root=old, share_installed=True))
        self.assertFalse((old / child).samefile(new / child))
        self.assertEqual((new / child).read_bytes(), self.payload)

    def test_personal_copy_and_missing_isolated_cli(self):
        seed = self.root / "user-media-tool-source"
        (seed / "bin").mkdir(parents=True)
        (seed / "bin/ffmpeg.exe").write_bytes(self.payload)
        self.zpath.unlink()
        self.assertTrue(ffmpeg_upstream.setup(self.root, self.spec, source_root=seed))
        self.assertEqual(self.dest.read_bytes(), self.payload)
        self.assertFalse(self.dest.samefile(seed / "bin/ffmpeg.exe"))
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(INSTALLER / "ffmpeg_upstream.py"),
             "--root", str(self.root), "--verify-only"],
            cwd=self.root, capture_output=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(b"Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
