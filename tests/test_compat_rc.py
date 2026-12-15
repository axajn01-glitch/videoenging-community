"""Non-generating checks for the 6 GB slot guard and offline media reuse."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from installer import compat_probe as probe, ffmpeg_upstream


def sha(data):
    return hashlib.sha256(data).hexdigest()


class AttentionGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.slot = Path(tmp.name).resolve()
        state = self.slot / "state"
        state.mkdir()
        cache = self.slot / "cache"
        self.output = state / "compat-probe.json"
        self.backup = state / "07B-attention-original.py.bak"
        self.old = (b'import math\r\ndef is_available():\r\n'
                    b'    """Return whether the compiled INT8 attention kernel supports this GPU."""\r\n'
                    b'    return True\r\n')
        self.new = (b'import math\r\nimport os\r\ndef is_available():\r\n'
                    b'    """Return whether the compiled INT8 attention kernel supports this GPU."""\r\n'
                    b'    # VIDEOENGINE 07-B: the bundled INT8 attention extension requires CUDA 13.\r\n'
                    b'    # The quantized H3 decoder checks this function outside the backend registry.\r\n'
                    b'    if os.environ.get("VIDEOENGINE_PROFILE") == "compat6-cu128":\r\n'
                    b'        return False\r\n    return True\r\n')
        packages = (cache / "h3", cache / "ming")
        self.paths = [base / "comfy_kitchen/sage_attention.py" for base in packages]
        for path in self.paths:
            path.parent.mkdir(parents=True)
            path.write_bytes(self.old)
        self.enterContext(patch.dict(os.environ, VIDEOENGINE_CACHE_ROOT=str(cache),
                                     VIDEOENGINE_PROBE_CACHE_ROOT="", VIDEOENGINE_PROFILE=probe.PROFILE))
        self.enterContext(patch.multiple(probe, __file__=str(self.slot / "app/installer/compat_probe.py"),
                                         ORIGINAL=sha(self.old), GUARDED=sha(self.new)))
        self.enterContext(patch.object(probe, "roots", return_value=packages))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_prepares_both_once_by_replacing_not_editing_files(self):
        previous = [path.stat() for path in self.paths]
        self.assertEqual(probe.prepare_slot(self.output), {"h3": sha(self.new), "ming": sha(self.new)})
        self.assertEqual([p.read_bytes() for p in self.paths], [self.new, self.new])
        for path, before in zip(self.paths, previous):
            self.assertFalse(os.path.samestat(before, path.stat()))
        self.assertEqual(self.backup.read_bytes(), self.old)
        with patch.object(probe, "_publish", side_effect=AssertionError("rewrote a guarded file")):
            probe.prepare_slot(self.output)

    def test_unknown_ming_or_existing_receipt_blocks_both(self):
        self.paths[1].write_bytes(b"unknown")
        with self.assertRaises(RuntimeError):
            probe.prepare_slot(self.output)
        self.paths[1].write_bytes(self.old)
        (self.slot / "install-receipt.json").write_bytes(b"{}")
        with self.assertRaises(RuntimeError):
            probe.prepare_slot(self.output)
        self.assertFalse(self.backup.exists())
        self.assertEqual([p.read_bytes() for p in self.paths], [self.old, self.old])

    def test_resume_an_interrupted_pair_and_refuse_a_damaged_backup(self):
        self.paths[0].write_bytes(self.new)
        self.backup.write_bytes(b"invalid")
        with self.assertRaises(RuntimeError):
            probe.prepare_slot(self.output)
        self.assertEqual(self.paths[1].read_bytes(), self.old)
        self.backup.write_bytes(self.old)
        probe.prepare_slot(self.output)
        self.assertEqual(self.paths[1].read_bytes(), self.new)

    def test_diagnostic_and_wrong_slot_are_read_only(self):
        with patch.object(probe, "check_all"):
            self.assertEqual(probe.run(self.output), 0)
            self.assertNotIn("attention_sha256", json.loads(self.output.read_bytes()))
        with self.assertRaises(RuntimeError):
            probe.prepare_slot(self.slot / "other.json")
        with patch.dict(os.environ, VIDEOENGINE_PROBE_CACHE_ROOT=str(self.slot / "cache")):
            with self.assertRaises(RuntimeError):
                probe.prepare_slot(self.output)
        self.assertEqual([p.read_bytes() for p in self.paths], [self.old, self.old])

    def test_failed_integrity_check_stops_before_cuda(self):
        self.paths[0].write_bytes(b"tampered")
        with patch.object(probe, "check_all") as check:
            self.assertEqual(probe.run(self.output, prepare=True), 1)
            check.assert_not_called()
        self.assertFalse(json.loads(self.output.read_bytes())["passed"])


class OfflineMedia(unittest.TestCase):
    def test_offline_copy_checks_programs_and_notices(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "models", Path(tmp) / "cache"
            spec = json.loads(Path(ffmpeg_upstream.__file__).with_name("ffmpeg-upstream.json").read_bytes())
            self.assertEqual(len(spec["installed_files"]), 4)
            for item in spec["installed_files"]:
                path = src / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                data = item["member"].encode()
                path.write_bytes(data)
                item.update(bytes=len(data), sha256=sha(data))
            self.assertTrue(ffmpeg_upstream.setup(dest, spec, source_root=src))
            self.assertTrue(ffmpeg_upstream.setup(dest, spec, verify_only=True))
            license_item = next(item for item in spec["installed_files"] if item["path"].endswith("/LICENSE"))
            (dest / license_item["path"]).write_bytes(b"wrong")
            self.assertFalse(ffmpeg_upstream.setup(dest, spec, verify_only=True))
            self.assertTrue(ffmpeg_upstream.setup(dest, spec, source_root=src))
            self.assertTrue(ffmpeg_upstream.setup(dest, spec, verify_only=True))


if __name__ == "__main__":
    unittest.main()
