"""Small offline ZIP fixtures. Nothing in the archive is executed."""
import contextlib
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import media_delta as md


def media(revision, extra=b"", padding=0):
    result = io.BytesIO()
    manifest = {"delivery_revision": revision, "padding": "x" * padding, "packages": [
        {"role": "runtime", "format": "direct-v1", "file": "runtime-plan.json"}]}
    with zipfile.ZipFile(result, "w") as z:
        z.writestr(md.ROOT + "Setup.exe", b"fixture")
        z.writestr(md.ROOT + "manifest.json", json.dumps(manifest), zipfile.ZIP_DEFLATED)
        z.writestr(md.ROOT + "runtime-plan.json", b"{}")
        z.writestr(md.ROOT + "app.zip", extra + random.Random(477).randbytes(160_000))
    return result.getvalue()


class DeltaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "旧版.zip"
        self.target = self.root / "新版.zip"
        self.out = self.root / "还原 ZIP.zip"
        self.delta = self.root / "new.vdelta"
        self.old = media("direct.3")
        self.new = media("direct.4", b"added before unchanged data" * 13)
        self.base.write_bytes(self.old)
        self.target.write_bytes(self.new)

    def command(self, create, **overrides):
        args = {"base": self.base, "base_sha256": md.sha(self.old), "target_sha256": md.sha(self.new)}
        if create:
            args.update(target=self.target, output=self.delta)
        else:
            args.update(delta=self.delta, delta_sha256=md.sha(self.delta.read_bytes()), output=self.out)
        args.update(overrides)
        argv = ["create" if create else "apply"]
        for key, value in args.items():
            argv.extend(("--" + key.replace("_", "-"), str(value)))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            md.main(argv)
        return json.loads(buf.getvalue())

    def test_roundtrip_reuses_shifted_data_and_is_reproducible(self):
        receipt = self.command(True)
        self.assertLess(receipt["delta_bytes"], len(self.new) // 5)
        self.assertEqual(receipt, self.command(False))
        self.assertEqual(self.new, self.out.read_bytes())
        self.assertEqual(receipt, self.command(True, output=self.root / "again.vdelta"))
        self.assertEqual(self.old, self.base.read_bytes())

    def test_wrong_or_partial_external_hash_no_publication(self):
        for args in ({"base_sha256": "0" * 64}, {"target_sha256": md.sha(self.new)[:12]}):
            with self.assertRaises(SystemExit):
                self.command(True, **args)
            self.assertFalse(self.delta.exists())
        self.command(True)
        for args in ({"base": self.target, "base_sha256": md.sha(self.new)},
                     {"target_sha256": md.sha(self.old)}, {"delta_sha256": "a" * 64}):
            with self.assertRaises(SystemExit):
                self.command(False, **args)
            self.assertFalse(self.out.exists())

    def test_bad_records_even_with_matching_delta_digest(self):
        self.command(True)
        valid = self.delta.read_bytes()
        header = valid[:md.HEADER.size]
        for data in (valid[:-1], valid + b"trailing", b"bad", header + md.RECORD.pack(0, 0),
                     header + md.RECORD.pack(len(self.old), 2), header + md.RECORD.pack(0, len(self.new) + 1),
                     header + md.RECORD.pack(md.LITERAL, 10) + b"short",
                     header + md.RECORD.pack(md.LITERAL, len(self.new)) + bytes(len(self.new))):
            self.delta.write_bytes(data)
            with self.assertRaises(SystemExit):
                self.command(False)
            self.assertFalse(self.out.exists())

    def test_rejects_unrelated_or_oversize_archives(self):
        for blob in (b"invalid", media("legacy"), media("direct.4", padding=65537)):
            self.target.write_bytes(blob)
            with self.assertRaises(SystemExit):
                self.command(True, target_sha256=md.sha(blob))
            self.assertFalse(self.delta.exists())
        with patch.object(md, "MAX_MEDIA", 100):
            with self.assertRaises(SystemExit):
                self.command(True)

    def test_oversized_restoration_rejected_before_copy(self):
        invalid = md.HEADER.pack(md.MAGIC, bytes.fromhex(md.sha(self.old)),
                                 bytes.fromhex(md.sha(self.new)), md.MAX_MEDIA + 1)
        with self.assertRaisesRegex(ValueError, "size"):
            md.restore(self.old, invalid, md.sha(self.new))

    def test_rejects_zip_traversal_without_extracting_anything(self):
        with zipfile.ZipFile(self.target, "a") as z:
            z.writestr(md.ROOT + "../unexpected", b"invalid")
        with self.assertRaises(SystemExit):
            self.command(True, target_sha256=md.sha(self.target.read_bytes()))
        self.assertFalse(self.delta.exists())

    def test_refuses_overwrite_during_creation_and_restore(self):
        self.command(True)
        before = self.delta.read_bytes()
        with self.assertRaises(SystemExit):
            self.command(True)
        self.assertEqual(before, self.delta.read_bytes())
        with self.assertRaises(SystemExit):
            self.command(False, output=self.base)
        self.assertEqual(self.old, self.base.read_bytes())

    def test_failed_publication_leaves_no_partial_file(self):
        before = set(self.root.iterdir())
        with patch.object(md.os, "fsync", side_effect=OSError("simulated disk error")):
            with self.assertRaises(SystemExit):
                self.command(True)
        self.assertEqual(before, set(self.root.iterdir()))

    def test_destination_created_during_write_wins(self):
        method = "rename" if md.os.name == "nt" else "link"
        publish = getattr(md.os, method)

        def occupy_and_publish(tmp, path):
            path.write_bytes(b"other process")
            publish(tmp, path)

        with patch.object(md.os, method, side_effect=occupy_and_publish):
            with self.assertRaises(SystemExit):
                self.command(True)
        self.assertEqual(self.delta.read_bytes(), b"other process")
        self.assertEqual(set(self.root.iterdir()), {self.base, self.target, self.delta})


if __name__ == "__main__":
    unittest.main()
