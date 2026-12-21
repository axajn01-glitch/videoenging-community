"""Offline packaging checks using tiny synthetic trees and no application processes."""
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_direct as build
import verify_delivery as verify


class DeliveryTests(TestCase):
    commit = "a" * 40

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_public_guide_matches_windows_package(self):
        guide = verify.guide({"source_commit": self.commit, "manifest_sha256": "b" * 64}).decode("utf-8")
        filename = f"videoenging-{verify.VERSION}-{verify.REVISION}-windows-x64.zip"
        root = Path(__file__).resolve().parents[2]
        for doc in (guide, (root / "README.md").read_text(encoding="utf-8"),
                    (root / "installer/INSTALL.md").read_text(encoding="utf-8")):
            self.assertIn(filename, doc)
            self.assertIn("Setup.exe", doc)
            self.assertIn("100 GiB", doc)
            self.assertIn("岩灰·冰蓝", doc)
            self.assertIn("进度", doc)
            self.assertIn("自动重试", doc)
            self.assertIn("Range", doc)
            self.assertIn("原位置继续", doc)
            self.assertNotIn("direct.9-windows-x64.zip", doc)
            self.assertNotIn("direct.10-windows-x64.zip", doc)
            self.assertIn("检查与修复", doc)
            self.assertNotIn("direct.5-windows-x64.zip", doc)
        self.assertIn("videoenging-community/issues/new", guide)
        self.assertNotIn("SHA256-DELTA", guide)
        self.assertNotIn("AGENTS.md", verify.REVIEWED_EDITS)

    def test_uv_projection_and_retries_are_bound_to_reviewed_bytes(self):
        self.assertEqual(verify.REVISION, "direct.11")
        for name in ("installer/direct/origins.py", "installer/tests/test_origins.py",
                     "installer/direct/wheel_source.py", "installer/direct/direct_runtime.py",
                     "installer/tests/test_direct_runtime.py"):
            self.assertIn(name, build.MAINTENANCE)
            self.assertNotIn(name, verify.REVIEWED_EDITS | verify.NEW_SOURCE | verify.NEW_APPLICATION)
        for name in ("installer/direct/origins.json", "installer/build_runtime.lock.json",
                     "installer/direct/wheels.lock.json", "installer/direct/ORIGINS.md"):
            self.assertNotIn(name, build.MAINTENANCE)

    def test_progress_edits_keep_pinned_inputs_and_membership(self):
        allowed = {
            "installer/direct/bootstrap.ps1", "installer/direct/direct_runtime.py",
            "installer/direct/wheel_source.py", "installer/download.py",
            "installer/tests/test_direct_runtime.py", "installer/tests/test_wheel_source.py",
            "installer/tests/test-setup-ui.ps1", "tests/test_installer_download.py",
            "tests/step7_direct.ps1",
        }
        self.assertLessEqual(build.PROGRESS_EDITS, allowed)
        self.assertFalse(build.PROGRESS_EDITS & (verify.NEW_SOURCE | verify.NEW_APPLICATION |
                                                verify.REVIEWED_EDITS | set(verify.PINS)))
        for name in allowed:
            self.assertEqual(name in build.MAINTENANCE, name in build.PROGRESS_EDITS)

    def test_only_reviewed_files_may_change(self):
        for name in ("installer/BUILD.md", "installer/INSTALL.md", "videoengine/app.py", "web/app.js"):
            self.assertIn(name, build.MAINTENANCE)
        self.assertEqual(len(verify.NEW_APPLICATION), 41)
        self.assertEqual(verify.sha("\n".join(sorted(verify.NEW_APPLICATION)).encode()), "238ecb514b6105c2e175d311cd83f6eb3fb3da9ef69768022d3fef9410ea3714")
        self.assertTrue({"web/particle-home.css", "web/quick-settings.js", "videoengine/shot_intent.py"} <= verify.NEW_APPLICATION)
        self.assertTrue({"installer/setup-ui.ps1", "installer/setup-core.ps1",
                         "tools/uninstall/Uninstall-VIDEOENGINE.ps1"} <= build.MAINTENANCE)
        self.assertIn("installer/uninstall-entry.ps1", build.BOOT)
        self.assertFalse({"videoengine/terms.py",
                          "videoengine/safety.py"} & build.MAINTENANCE)
        self.assertLessEqual(verify.NEW_APPLICATION, build.ADDED)
        self.assertLessEqual(verify.NEW_APPLICATION, verify.NEW_SOURCE)
        for name in ("installer/models.json", "installer/direct/wheels.lock.json",
                     "installer/channels.ps1", "installer/open.ps1", "installer/licenses/DIRECT.txt",
                     "installer/licenses/MiniMax-H3.txt", "installer/licenses/MiniMax-H3-Image.txt",
                     "installer/preflight.ps1", "installer/direct/WHEELS.md"):
            self.assertNotIn(name, build.MAINTENANCE)
        bad = self.root / "bad.zip"
        bad.write_bytes(b"incorrect base")
        with self.assertRaisesRegex(ValueError, "direct.6 size"):
            build.previous_media(bad, None, True)
        with patch.object(bad.__class__, "stat") as size, patch.object(build, "read_small", return_value=b"old"):
            size.return_value.st_size = 4187960
            with self.assertRaisesRegex(ValueError, "pinned direct.6"):
                build.previous_media(bad, None, True)

    def test_application_requires_terms_and_safety_without_extra_weights(self):
        baseline = {"README.md": b"old", "installer/licenses/MiniMax-H3.txt": b"original"}
        files = {**baseline, "README.md": b"changed", **{k: b"pass" for k in verify.NEW_APPLICATION}}
        with patch.object(verify, "APP_FINGERPRINT", verify.fingerprint(baseline)):
            verify.review_application(files)
            for path in verify.NEW_APPLICATION:
                for variant in [None, b"", b"binary\0"]:
                    modified = files.copy()
                    if variant is None:
                        modified.pop(path)
                    else:
                        modified[path] = variant
                    with self.subTest(path=path, variant=variant), self.assertRaises(ValueError):
                        verify.review_application(modified)
            for path in ("unknown.safetensors", "tests/test_safety.py", "installer/licenses/MiniMax-H3.txt"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    verify.review_application({**files, path: b"unreviewed"})

    def test_reviewed_node_tests_are_source_only(self):
        verify.check_text("tests/test_progress_poll.cjs", b"pass", source=True)
        with self.assertRaises(ValueError):
            verify.check_text("tests/test_progress_poll.cjs", b"pass")

    def test_source_rejects_unreviewed_text_even_when_git_tracked(self):
        baseline = {"README.md": b"old", "code.py": b"unchanged"}
        edits = {"README.md"}
        additions = {"tools/check.py"}
        with patch.object(verify, "REVIEWED_EDITS", edits), patch.object(verify, "NEW_SOURCE", additions), \
                patch.object(verify, "SOURCE_FINGERPRINT", verify.fingerprint(baseline)):
            files = dict(baseline, **{"README.md": b"updated", "tools/check.py": b"pass"})
            verify.review_source(files)
            for modified in ({**files, "code.py": b"changed"}, {**files, "private.md": b"private"},
                             {k: v for k, v in files.items() if k != "code.py"}, baseline,
                             {**files, "README.md": b"binary\0data"}):
                with self.subTest(names=modified.keys()), self.assertRaises(ValueError):
                    verify.review_source(modified)

    def test_zip_rejects_extra_bytes_member_metadata_and_excessive_expansion(self):
        clean = build.archive({"x.py": b"ok"})
        self.assertEqual(verify.read_zip(clean, direct=True), {"x.py": b"ok"})
        for bad in (b"prefix" + clean, clean + b"tail", build.archive({"x.py": b"ok"}, comment=b"extra")):
            with self.assertRaises(ValueError):
                verify.read_zip(bad, direct=True)
        with patch.object(verify, "MAX_ARCHIVE", 1024), self.assertRaisesRegex(ValueError, "expanded"):
            verify.read_zip(build.archive({"x.py": b" " * 4096}), direct=True)

    def test_unchanged_plan_including_disclosure(self):
        spec = {"files": {"installer/licenses/DIRECT.txt": "f" * 64}, "format": "direct-v1"}
        plan = build.encoded(spec)
        with patch.object(verify, "PLAN_SHA", verify.sha(plan)):
            verify.check_plan_baseline(plan)
            for changed in (plan + b" ", build.encoded(dict(spec, extra="unreviewed")),
                            build.encoded(dict(spec, files={"installer/licenses/DIRECT.txt": "a" * 64}))):
                with self.assertRaisesRegex(ValueError, "acquisition plan"):
                    verify.check_plan_baseline(changed)

    def test_disclosures_required_in_both_contexts(self):
        text = ("MiniMax H3 · MiniMax-H3-Image 第 V 节 附件 A 欧盟、英国、韩国和美国 输出 "
                "W006、W007 territory 联网 hf-mirror.com modelscope.cn 举报 " 'class="model-license"').encode()
        files = {"web/index.html": text, "installer/setup-ui.ps1": text,
                 "installer/setup-core.ps1": b"territory component_rights",
                 "web/app.js": b"X-Videoengine-Disclosure", "videoengine/terms.py": b"X-Videoengine-Disclosure",
                 "videoengine/app.py": b"terms.require_disclosure(request)"}
        verify.check_disclosures(files)
        for name, data in files.items():
            phrase = b"MiniMax-H3-Image" if data == text else data
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "missing"):
                verify.check_disclosures({**files, name: data.replace(phrase, b"")})

    def test_plan_checks_contents_and_lock_groups(self):
        files = {name: b"file" for name in build.DIRECT}
        files["installer/direct/wheels.lock.json"] = b'{"groups":{"wheel":1}}'
        files["installer/build_runtime.lock.json"] = b'{"groups":{"runtime":2}}'
        files[build.INVENTORY] = files["installer/build_runtime.lock.json"]
        plan = dict(format="direct-v1", baseline={"runtime": 2}, wheel_groups={"wheel": 1},
                    files={name: build.sha(files[name]) for name in build.DIRECT})
        verify.verify_plan(build.encoded(plan), files, files)
        with self.assertRaisesRegex(ValueError, "wheel groups"):
            verify.verify_plan(build.encoded(dict(plan, wheel_groups={})), files, files)
        changed = dict(files, **{"installer/direct/origins.py": b"other"})
        for app, outer in ((files, changed), (changed, changed)):
            with self.assertRaisesRegex(ValueError, "runtime plan file"):
                verify.verify_plan(build.encoded(plan), app, outer)
        plan["files"].pop("installer/direct/bootstrap.ps1")
        with self.assertRaisesRegex(ValueError, "plan membership"):
            verify.verify_plan(build.encoded(plan), files, files)

    def test_source_includes_exact_committed_files_not_working_data(self):
        name = ".github/workflows/windows-regression.yml"
        path = self.root / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"content")
        (self.root / "personal.log").write_bytes(b"private")
        oid = sha1(b"blob 7\0content").hexdigest()
        listing = {name: ["100644", "blob", oid]}
        with patch.object(build, "ROOT", self.root), patch.object(build, "list_source", return_value=listing), \
                patch.object(verify, "NEW_SOURCE", set()), patch.object(verify, "REVIEWED_EDITS", set()), \
                patch.object(verify, "SOURCE_FINGERPRINT", verify.fingerprint({name: b"content"})):
            archive = build.source_archive(self.commit)
            self.assertEqual(verify.read_zip(archive, source=True), {"videoenging/" + name: b"content"})
            with self.assertRaises(ValueError):
                verify.read_zip(archive)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "different file"):
                build.source_archive(self.commit)
            listing["personal.log"] = ["100644", "blob", oid]
            path.write_bytes(b"content")
            with self.assertRaisesRegex(ValueError, "Review source file"):
                build.source_archive(self.commit)

    def test_assets_require_correct_source_fingerprint_and_contents(self):
        notices = self.root / "input.zip"
        notices.write_bytes(b"test license")
        app = {"a.py": b"ok"}
        outer = build.archive({"app.zip": build.archive(app)}, build.PREFIX)
        proof = dict(source_commit=self.commit, notices_sha256=build.sha(notices.read_bytes()),
                     revision=build.REVISION, manifest_sha256="b" * 64)
        out = self.root / "release"
        out.mkdir()

        def check(files, comment):
            source = build.archive(files, "videoenging/", comment)
            with patch.object(build, "source_archive", return_value=source):
                outputs = build.release_assets(outer, proof, notices.read_bytes())
            for name, body in outputs.items():
                (out / name).write_bytes(body)
            with patch.object(verify, "verify", return_value=proof), patch.object(verify, "review_source"):
                return verify.verify_assets(out)

        self.assertEqual(check(app, self.commit.encode())["source_files"], 1)
        (out / "DIRECT-INSTALL.md").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "DIRECT-INSTALL.md"):
            verify.verify_assets(out)
        guide = (out / "DIRECT-INSTALL.md").read_bytes()
        hashes = out / "SHA256-DIRECT.txt"
        lines = hashes.read_text(encoding="utf8").splitlines()
        lines = [build.sha(guide) + "  DIRECT-INSTALL.md" if line.endswith("DIRECT-INSTALL.md") else line
                 for line in lines]
        hashes.write_text("\n".join(lines) + "\n", encoding="utf8")
        with patch.object(verify, "verify", return_value=proof), self.assertRaisesRegex(ValueError, "guide content"):
            verify.verify_assets(out)
        with self.assertRaisesRegex(ValueError, "source commit"):
            check(app, b"b" * 40)
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            check({"a.py": b"no"}, self.commit.encode())
        (out / "foreign.zip").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "release folder"):
            check(app, self.commit.encode())

    def test_check_all_source_members_and_reject_hidden_hook(self):
        name = "tools/maintenance.py"
        body = b"print(42)\n"
        oid = sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
        entry = f"100644 blob {oid}\t{name}\0".encode()
        with self.assertRaises(ValueError):
            verify.read_zip(build.archive({".githooks/pre-push": body}, "videoenging/"), source=True)
        tree = verify.read_zip(build.archive({name: body}, "videoenging/"), source=True)
        with patch.object(verify.subprocess, "check_output", side_effect=[self.commit.encode(), entry] * 3):
            verify.check_source_tree(self.commit, tree)
            with self.assertRaisesRegex(ValueError, "extra source"):
                verify.check_source_tree(self.commit, dict(tree, other=b"extra"))
            with self.assertRaisesRegex(ValueError, "source object"):
                verify.check_source_tree(self.commit, {"videoenging/" + name: b"changed"})


if __name__ == "__main__":
    main()
