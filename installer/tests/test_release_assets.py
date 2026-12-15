"""Small, offline archive transfer checks. No Windows application or model is run."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from installer import build_release as build, release_assets as assets, verify_release as checks


class TransferTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.files = {"a.txt": self.path / "a.txt", "中文/b.txt": self.path / "b.txt"}
        for i, p in enumerate(self.files.values()):
            p.write_bytes(bytes(range(256)) * (i + 2))
        self.hashes = {name: build.sha256(p) for name, p in self.files.items()}

    def write(self):
        return assets.stream_bundle(self.files, self.hashes, self.path, limit=317)

    def test_plan_and_restore_digests_match(self):
        plan = assets.stream_bundle(self.files, self.hashes, limit=317)
        self.assertEqual(len(list(self.path.iterdir())), 2)
        self.assertGreater(len(plan["parts"]), 2)
        self.assertEqual(plan, self.write())
        assets.verify_parts(self.path, plan, self.hashes)
        raw = b"".join((self.path / row["file"]).read_bytes() for row in plan["parts"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), plan["sha256"])
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(z.testzip(), None)
            self.assertEqual(z.read(build.RELEASE + "/中文/b.txt"), self.files["中文/b.txt"].read_bytes())

    def test_corrupt_missing_and_wrong_order(self):
        data = self.write()
        seg = self.path / data["parts"][0]["file"]
        data["parts"].reverse()
        with self.assertRaisesRegex(ValueError, "Invalid volume"):
            assets.verify_parts(self.path, data, self.hashes)
        data["parts"].reverse()
        seg.write_bytes(b"x" * seg.stat().st_size)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            assets.verify_parts(self.path, data, self.hashes)
        seg.unlink()
        with self.assertRaises(FileNotFoundError):
            assets.verify_parts(self.path, data, self.hashes)

    def test_no_overwrite_and_mutations(self):
        self.write()
        with self.assertRaises(FileExistsError):
            self.write()
        self.files["a.txt"].write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "Input changed"):
            assets.stream_bundle(self.files, self.hashes)
        with self.assertRaises(ValueError):
            assets.Volumes(None, 2**31)

    def test_model_and_application_allowlist(self):
        selected = build.application_files()
        self.assertIn(build.FACE, selected)
        self.assertIn("installer/download_ranges.json", selected)
        self.assertIn("installer/compat_probe.py", selected)
        self.assertIn("tools/restore-volumes/Restore-Zip.ps1", selected)
        self.assertEqual({x for x in selected if x.endswith(".safetensors")}, {build.FACE})
        self.assertFalse(any(".videoengine" in x or x.endswith((".db", ".mp4", ".part")) for x in selected))
        for name in set(build.PINNED_JSON) | {build.FACE}:
            build.check_pin(name, (ROOT / name).read_bytes())
            with self.assertRaises(ValueError):
                build.check_pin(name, b"{}")
        with self.assertRaises(ValueError):
            build.check_pin("other.safetensors", b"invalid")

    def test_refresh_is_bound_to_runtime(self):
        manifest = {"version": build.VERSION, "channel": "preview",
                    "packages": [{"role": "runtime", "bytes": 1, "sha256": "0" * 64}]}
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as z:
            for name, path in self.files.items():
                z.write(path, build.RELEASE + "/" + name)
            z.writestr(build.RELEASE + "/UPDATE.txt", build.refresh_guide(manifest))
        hashes = self.hashes | {"runtime.zip": "0" * 64}
        with zipfile.ZipFile(raw) as z:
            checks.check_update(None, z, manifest, hashes, refresh=True)
            manifest["packages"][0]["sha256"] = "1" * 64
            with self.assertRaisesRegex(ValueError, "UPDATE.txt"):
                checks.check_update(None, z, manifest, hashes, refresh=True)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_windows_restore_preserves_existing_files(self):
        data = self.write()
        (self.path / "volumes.json").write_text(json.dumps(data), encoding="utf-8")
        script = self.path / "Restore-Zip.ps1"
        shutil.copyfile(ROOT / "tools/restore-volumes" / script.name, script)
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(script)]
        def run(ok):
            result = subprocess.run(args, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        output = self.path / data["file"]
        interrupted = self.path / (data["file"] + ".restoring")
        interrupted.write_bytes(b"preserve")
        run(False)
        self.assertEqual(interrupted.read_bytes(), b"preserve")
        interrupted.unlink()
        run(True)
        self.assertEqual(build.sha256(output), data["sha256"])
        run(True)
        output.write_bytes(b"other")
        run(False)
        self.assertEqual(output.read_bytes(), b"other")
        output.unlink()
        part = self.path / data["parts"][1]["file"]
        part.write_bytes(b"x" * part.stat().st_size)
        run(False)
        self.assertFalse(output.exists())
        self.assertFalse(interrupted.exists())


if __name__ == "__main__":
    unittest.main()
