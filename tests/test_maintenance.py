"""Offline contract for the Windows maintenance selector. No installed application needed."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import maintenance as m


class Maintenance(unittest.TestCase):
    def test_local_licence_checks_follow_source_and_original_text(self):
        for path in ("videoengine/app.py", "videoengine/terms.py", "videoengine/safety.py",
                     "installer/licenses/MiniMax-H3.txt", "installer/licenses/MiniMax-H3-Image.txt",
                     "web/app.js", "installer/setup-ui.ps1"):
            with self.subTest(path):
                self.assertFalse(m.select([path])[1])
                self.assertTrue({"tests/test_terms.py", "tests/test_safety.py"} <= m.expected_tests([path]))
                scope, layers = m.affected([path])
                self.assertIn("licenses", scope)
                self.assertIn("L5", layers)
                self.assertNotIn("L4", layers)
        for module in ("terms", "safety", "app"):
            self.assertIn("tests/test_workspace.py", m.expected_tests([f"videoengine/{module}.py"]))
        self.assertNotIn("tests/test_workspace.py", m.expected_tests(["web/favicon.svg"]))

    def test_docs_do_not_invalidate_install_or_movies(self):
        self.assertEqual(m.select(["README.md", "工作步骤.md", "docs/management/QUALITY.md"]), (set(), []))
        self.assertEqual(m.select(["installer/THIRD_PARTY.md"])[0], {"delivery"})

    def test_private_memory_change_has_specific_tests(self):
        groups, unknown = m.select(["videoengine/memory.py"])
        self.assertEqual((groups, unknown), ({"memory"}, []))
        self.assertEqual(m.IMPACT["memory"], "A7")

    def test_model_and_runtime_changes_reopen_relevant_profiles(self):
        for path in ["installer/models.json", "installer/build_runtime.lock.json", "installer/direct/wheels.lock.json"]:
            groups, unknown = m.select([path])
            self.assertFalse(unknown)
            self.assertTrue({"setup", "profile", "delivery", "creation"} <= groups)
        self.assertIn("download", m.select(["installer/download_ranges.json"])[0])

    def test_installer_change_does_not_invoke_production(self):
        groups, unknown = m.select(["installer/preflight.ps1", "installer/direct/origins.py"])
        self.assertFalse(unknown)
        self.assertFalse(groups & {"web", "creation", "export"})
        self.assertTrue({"setup", "fetch", "switch"} <= groups)
        self.assertNotIn("test_h3_conversion_keeps_native_trim_handles", m.OFFLINE["test_h3_routing.py"])

    def test_unknown_requires_review_and_does_not_execute_an_unknown_test(self):
        groups, unknown = m.select(["tests/test_new.py"])
        self.assertEqual(unknown, ["tests/test_new.py"])
        self.assertEqual(groups, set(m.CHECKS))
        self.assertNotIn("tests/test_new.py", " ".join(m.CHECKS.values()))

    def test_anchor_rules_leave_new_implementations_unmapped(self):
        for path in ("installer/direct/new_source.py", "installer/setup_experimental.py",
                     "videoengine/media_new.py", "web/new-module.js", "tools/maintenance.py.bak"):
            self.assertEqual(m.select([path])[1], [path])
            scopes, layers = m.affected([path])
            self.assertTrue(m.A_ITEMS <= scopes)
            self.assertEqual(layers, ["L1", "L2", "L3", "L4", "L5"])

    def test_dependency_layers_and_inheritance_survive_extra_package_checks(self):
        self.assertEqual(m.affected(["README.md"]), (set(), []))
        self.assertEqual(m.affected(["tests/test_memory.py"]), (set(), ["L1"]))
        self.assertEqual(m.affected(["videoengine/memory.py"]), ({"A7"}, ["L1", "L2"]))
        self.assertIn("A3", m.affected(["videoengine/paths.py"])[0])
        self.assertIn("A4", m.affected(["videoengine/prop_match.py"])[0])
        self.assertIn("L4", m.affected(["installer/direct/wheels.lock.json"])[1])
        jobs = m.expected_tests(["tools/release_gate.py"], True, True, True, True)
        self.assertTrue({m.VERIFY, m.PREFLIGHT, m.TRANSITION, "tests/test_release_gate.py",
                         "installer/tests/test_origins.py"} <= jobs)
        self.assertNotIn("tests/test_h3_routing.py", jobs)
        self.assertIn("installer/tests/test_origins.py", m.expected_tests(["installer/licenses/DIRECT.txt"]))
        self.assertEqual(m.affected(["tools/release_gate.py"])[0], {"distribution"})

    def test_all_registered_tests_exist(self):
        for group, items in m.CHECKS.items():
            self.assertIn(group, m.IMPACT)
            for path in items.split():
                self.assertTrue((m.ROOT / path).is_file(), path)
                self.assertIn(group, m.select([path])[0])

    @patch("builtins.print", lambda *a, **kw: None)
    def test_distinguish_skip_failure_and_timeout(self):
        for code, total, expected in [(0, 2, "partial"), (0, 1, "uncovered"), (1, 1, "failed")]:
            log = b"VE_UNIT " + json.dumps(dict(total=total, skipped=["fixture"], expected_failures=[])).encode()
            with patch.object(m.subprocess, "run", return_value=subprocess.CompletedProcess([], code, log)):
                self.assertEqual(m.run("test.py")["status"], expected)
        with patch.object(m.subprocess, "run", side_effect=subprocess.TimeoutExpired("fixture", 1)):
            self.assertEqual(m.run("test.py")["status"], "failed")

    def test_unexpected_success_output_is_not_accepted(self):
        with patch.object(m.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"Ran 7 tests")):
            self.assertEqual(m.run("test.py")["status"], "uncovered")

    @patch("builtins.print", lambda *a, **kw: None)
    def test_zero_exit_without_valid_receipt_cannot_pass(self):
        for path, log in [
            ("test.py", b"VE_UNIT {"),
            ("test.py", b'VE_UNIT {"total":true,"skipped":[],"expected_failures":[]}'),
            ("test.py", b'VE_UNIT {"total":3,"skipped":[],"expected_failures":[],"status":"passed"}'),
            ("test.py", b'VE_UNIT {"total":1,"skipped":[],"expected_failures":["known"]}'),
            ("test.py", b"VE_UNIT {}\nVE_UNIT {}"),
            (m.VERIFY, b""),
            (m.VERIFY, b'{"source_tree_verified":false}'),
            (m.PREFLIGHT, b'{"passed":false}'),
            (m.TRANSITION, b'{"passed":true,"checks":0}'),
            ("tests/step7_preflight.ps1", b'{"passed":true,"cases":[]}'),
            ("tests/step7_direct.ps1", b"Skipped"),
            ("tests/test_progress_poll.cjs", b"no tests"),
        ]:
            with self.subTest(path=path, log=log), patch.object(
                    m.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, log)):
                self.assertIn(m.run(path)["status"], ["failed", "uncovered"])

    def test_receipt_must_match_exact_media(self):
        target = dict(version="candidate", delivery_revision="direct.X", source_commit="a" * 40,
                      sha256="b" * 64, manifest_sha256="c" * 64)
        proof = dict(revision="direct.X", source_commit="a" * 40,
                     package_sha256="b" * 64, manifest="c" * 64)
        item = dict(test=m.PREFLIGHT, proof=proof)
        self.assertTrue(m.proof_matches({"media": target}, item))
        for key in proof:
            changed = dict(item, proof={**proof, key: "wrong"})
            self.assertFalse(m.proof_matches({"media": target}, changed))

    def test_changed_attachment_refused_even_with_unchanged_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            index = folder / "SHA256-DIRECT.txt"
            index.write_bytes(b"fixture")
            names = ["source.zip", "media.zip", "license.zip", "guide.md"]
            for name in names:
                (folder / name).write_bytes(name.encode())
            proof = dict(assets={name: m.digest(folder / name) for name in names}, index_sha256=m.digest(index))
            m.recheck_assets(folder, proof)
            (folder / "license.zip").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "license.zip"):
                m.recheck_assets(folder, proof)

    def test_node_result_includes_skipped_and_cancelled_cases(self):
        tap = "# tests 2\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 0\n"
        status, counts = m.parse_result("test.cjs", tap)
        self.assertEqual((status, counts["total"], len(counts["skipped"])), ("partial", 2, 1))
        self.assertEqual(m.parse_result("test.cjs", tap.replace("cancelled 0", "cancelled 1"))[0], "failed")
        self.assertEqual(m.parse_result("test.cjs", tap + tap)[0], "uncovered")

    def test_syntax_checks_do_not_execute_changed_code(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            files = {"dry.py": "raise RuntimeError()", "bad.py": "if", "bad.json": "["}
            for filename, value in files.items():
                (root / filename).write_text(value, encoding="utf8")
            checked = m.static_checks([*files, "deleted.py"], root)
            self.assertEqual([c["status"] for c in checked], ["passed", "failed", "failed"])

    def test_dirty_source_after_execution_invalidates_receipt_and_blocks_push(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "review.json"
            state = dict(head="a" * 40, tree="c" * 40, dirty=False)
            with patch.object(m, "source_state", side_effect=[state, dict(state, dirty=True)]), patch.object(
                    m, "changes", return_value=("b" * 40, ["videoengine/memory.py"])), patch.object(
                    m, "run", return_value=dict(test="tests/test_memory.py", status="passed")), patch.object(
                    m, "checked_push") as push, patch.object(sys, "argv", ["maintenance", "--base", "HEAD",
                    "--push-branch", "fix", "--report", str(target)]):
                self.assertEqual(m.main(), 1)
                push.assert_not_called()
            report = json.loads(target.read_text(encoding="utf8"))
            self.assertFalse(report["source_stable"])
            self.assertEqual(report["status"], "failed")
            self.assertFalse(report["unchanged_candidates"])

    def test_git_base_accounts_for_old_path_local_edits_and_new_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            def git(*args):
                return m.git(*args, root=root)
            git("init", "--quiet", "--template=")
            for filename in ("旧脚本.py", "README.md"):
                (root / filename).write_text("first", encoding="utf8")
            git("add", "旧脚本.py", "README.md")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
            git("mv", "旧脚本.py", "new.py")
            (root / "README.md").write_text("edited", encoding="utf8")
            git("add", "README.md")
            (root / "README.md").write_text("first", encoding="utf8")
            (root / "new test.py").write_text("test", encoding="utf8")
            base, names = m.changes("HEAD", root)
            self.assertEqual(base, git("rev-parse", "HEAD"))
            self.assertEqual(set(names), {"旧脚本.py", "new.py", "README.md", "new test.py"})

    def test_bad_digest_is_refused_before_package_code(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tiny.zip"
            manifest = dict(version="fixture", source_commit="c" * 40, delivery_revision="test", channel="preview")
            with zipfile.ZipFile(path, "w") as bundle:
                bundle.writestr("VIDEOENGINE-Windows-x64/manifest.json", json.dumps(manifest))
            self.assertEqual(m.medium(path, m.digest(path))["source_commit"], "c" * 40)
            with self.assertRaises(ValueError):
                m.medium(path, "a" * 64)

    def test_manual_subset_never_claims_inheritance_and_plan_never_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "plan.json"
            with patch.object(m, "run", side_effect=AssertionError), patch.object(sys, "argv",
                    ["maintenance", "--paths", "web/app.js", "--plan", "--report", str(path)]):
                self.assertEqual(m.main(), 0)
            plan = json.loads(path.read_text(encoding="utf8"))
            self.assertEqual(plan["status"], "plan")
            self.assertEqual(plan["unchanged_candidates"], [])
            self.assertIn("web", plan["groups"])
            self.assertEqual(plan["unexecuted"], plan["tests"])
            self.assertEqual(set(plan["tests"]), m.expected_tests(["web/app.js"]))
            self.assertIsNone(plan["source_stable"])

    def test_push_checks_clean_branch_and_pins_the_exact_tested_commit(self):
        head = "a" * 40
        for branch, revision, dirty in [("wrong", head, ""), ("fix", "b" * 40, ""), ("fix", head, " M x")]:
            with patch.object(m, "git", side_effect=["", branch, revision, dirty]) as git:
                with self.assertRaises(ValueError):
                    m.checked_push("fix", head)
                self.assertFalse(any(call.args[0] == "push" for call in git.call_args_list))
        with patch.object(m, "git", side_effect=["", "fix", head, "", ""]) as git:
            m.checked_push("fix", head)
            git.assert_called_with("push", "--no-follow-tags", "origin", head + ":refs/heads/fix")

    def test_push_never_runs_on_failure_or_unmapped_changes(self):
        for path, status in [("new-component", "passed"), ("videoengine/memory.py", "failed")]:
            with patch.object(m, "source_state", return_value=dict(head="a" * 40, tree="c" * 40,
                    dirty=False)), patch.object(m, "changes",
                    return_value=("b" * 40, [path])), patch.object(m, "checked_push") as push, patch.object(
                    m, "run", side_effect=lambda name, *_: {"test": name, "status": status}), patch.object(sys, "argv",
                    ["maintenance", "--base", "HEAD", "--push-branch", "fix"]):
                self.assertNotEqual(m.main(), 0)
                push.assert_not_called()
