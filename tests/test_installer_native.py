"""No CUDA, model, setup or network calls. Exercise the import gate and receipts."""

from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from installer import native_probe as probe


class NativeProbe(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.output = self.base / "result.json"
        self.scripts = self.base / "h3-first-frame/runtime/venv/Scripts"
        self.site = self.scripts / "Lib/site-packages"
        self.site.mkdir(parents=True)
        self.py = self.scripts / "python.exe"
        self.py.touch()
        self.module = self.site / "fixture.pyd"
        self.module.touch()
        self.enterContext(patch.dict(os.environ, VIDEOENGINE_CACHE_ROOT=str(self.base)))
        self.enterContext(patch.object(probe, "sys", SimpleNamespace(
            flags=SimpleNamespace(isolated=True), dont_write_bytecode=True, executable=str(self.py),
            stderr=StringIO())))
        self.load = self.enterContext(patch.object(probe.importlib, "import_module",
                                                  return_value=SimpleNamespace(__file__=self.module)))

    def test_required_extensions_and_preserved_receipts(self):
        self.assertEqual(probe.run(self.output), 0)
        record = json.loads(self.output.read_bytes())
        self.assertTrue(record["passed"])
        self.assertEqual(record["loaded"], list(probe.EXTENSIONS))
        with self.assertRaises(FileExistsError):
            probe.run(self.output)

    def test_dll_error_stops_at_failing_extension_and_keeps_traceback(self):
        self.load.side_effect = [self.load.return_value, ImportError("DLL load failed")]
        self.assertEqual(probe.run(self.output), 1)
        record = json.loads(self.output.read_bytes())
        self.assertFalse(record["passed"])
        self.assertEqual(record["checking"], probe.EXTENSIONS[1])
        self.assertEqual(self.load.call_count, 2)
        self.assertIn("ImportError: DLL load failed", record["traceback"])
        self.assertIn("保留原安装", probe.sys.stderr.getvalue())

    def test_foreign_extension_cannot_pass(self):
        outside = self.base / "foreign.pyd"
        outside.touch()
        self.load.return_value = SimpleNamespace(__file__=outside)
        self.assertEqual(probe.run(self.output), 1)
        self.assertFalse(json.loads(self.output.read_bytes())["passed"])

    def test_wrong_interpreter_stops_before_importing(self):
        probe.sys.executable = str(self.module)
        self.assertEqual(probe.run(self.output), 1)
        self.load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
