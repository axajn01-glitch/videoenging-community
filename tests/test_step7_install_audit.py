import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from installer import audit_install as audit


class InstalledDependencyAudit(unittest.TestCase):
    def test_child_does_not_inherit_developer_python_path_or_service_overrides(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, {"PATH": "developer-bin", "PYTHONHOME": "developer-python",
                                        "PYTHONPATH": "developer-site", "VIDEOENGINE_H3_SERVICE": "old-worker",
                                        "VIDEOENGINE_PYTHON": "old-python"}):
                child = audit.isolated_environment(root / "profile", root / "cache", "GPU-fixture")
            self.assertEqual(Path(child["USERPROFILE"]), root / "profile")
            self.assertNotIn("developer-bin", child["PATH"])
            self.assertEqual(child["VIDEOENGINE_GPU_UUID"], "GPU-fixture")
            self.assertEqual(Path(child["VIDEOENGINE_PYTHON"]), root / "cache" / audit.PYTHON)
            self.assertTrue({"PYTHONPATH", "PYTHONHOME", "VIDEOENGINE_H3_SERVICE"}.isdisjoint(child))

    def test_release_anchors_must_match_extracted_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = {"packages": []}
            anchors = {"app": ("videoengine/app.py", "videoengine/paths.py", "web/app.js", "installer/selfcheck.py"),
                       "runtime": (audit.PYTHON, audit.PYTHON.parent / "python311.dll",
                                   audit.CU130 / "torch/__init__.py", audit.COMFY / "main.py")}
            for role, files in anchors.items():
                bundle = root / (role + ".zip")
                with zipfile.ZipFile(bundle, "w") as z:
                    for f in files:
                        p = root / role / f
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(b"fixture")
                        z.writestr(Path(f).as_posix(), b"fixture")
                manifest["packages"].append({"role": role, "file": bundle.name, "bytes": bundle.stat().st_size,
                                             "sha256": audit.sha(bundle)})
            (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(set(audit.verify_archives(root, root / "app", root / "runtime")["packages"]),
                             {"app", "runtime"})
            (root / "app/web/app.js").write_bytes(b"substitute")
            with self.assertRaisesRegex(RuntimeError, "differs"):
                audit.verify_archives(root, root / "app", root / "runtime")

    def test_existing_external_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            private, sibling = root / "slot", root / "slot-old"
            private.mkdir()
            sibling.mkdir()
            escaped = sibling / "python.exe"
            escaped.write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                audit.require_file(private, escaped)


if __name__ == "__main__":
    unittest.main()
