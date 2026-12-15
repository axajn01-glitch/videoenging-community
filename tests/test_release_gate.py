"""Negative release checks use only local metadata and tiny disposable files."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import release_gate as gate


class Gate(unittest.TestCase):
    def setUp(self):
        self.name = "tests/test_maintenance.py"
        self.report = dict(status="passed", skipped=0, tests=[self.name], unexecuted=[], not_run=[],
                           changed=["tools/maintenance.py"],
                           checks=[dict(test=self.name, returncode=0, total=9, skipped=[], status="passed")])
        self.status = '<a id="rc"></a>\n' + "".join(
            f"| A{i} 能力 | 通过，原记录 | 已复核的范围 |\n" for i in range(1, 8))
        self.status += "| DEFECT | 无当前阻断缺陷 | 受影响范围有对应回执 |\n"

    def validate(self):
        return gate.validate_jobs(self.report, {self.name})

    def test_only_matching_executed_suite(self):
        self.assertEqual(self.validate(), ({}, []))
        for changes in [dict(status="plan"), dict(status="failed"), dict(unexecuted=[self.name]),
                        dict(tests=[]), dict(tests=[self.name]*2), dict(checks=[]), dict(skipped=1)]:
            with self.subTest(changes), patch.dict(self.report, changes), self.assertRaises(ValueError):
                self.validate()

    def test_summary_does_not_override_failure_no_cases_or_fake_partial(self):
        for changed in [dict(returncode=9), dict(status="failed"), dict(status="uncovered"), dict(total=0),
                        dict(status="partial"), dict(skipped=["hidden"]), dict(total=False)]:
            with self.subTest(changed), patch.dict(self.report["checks"][0], changed), self.assertRaises(ValueError):
                self.validate()

    def test_optional_and_unreviewed_skips_are_distinct(self):
        def decide(skip):
            self.report.update(status="partial", skipped=1)
            self.report["checks"][0].update(status="partial", skipped=[skip])
            _, skips = self.validate()
            return gate.decisions(self.report, skips, True, None, self.status, self.status)
        result = decide("new-case: no results")
        self.assertIn("unreviewed-skips", result["holds"]["candidate"])
        self.assertFalse(result["publication_authorized"])
        optional = decide("test_origins.Origins.test_enrolled_archive: Optional qualified runtime")
        self.assertEqual(optional["holds"]["candidate"], [])
        self.assertTrue(optional["skipped"])

    def test_old_evidence_is_not_a_new_clean_install_or_approval(self):
        result = gate.decisions(self.report, [], True, "receipt", self.status, self.status)
        self.assertEqual(set(result["inherited"]), gate.ci.A_ITEMS)
        self.assertTrue(result["holds"]["preview"])
        self.assertIn("not-stable-channel", result["holds"]["stable"])
        self.assertFalse(result["publication_authorized"])

    def test_affected_and_superseded_evidence(self):
        self.report["changed"] = ["videoengine/memory.py"]
        current = self.status.replace("A2 能力 | 通过", "A2 能力 | 待验证")
        result = gate.decisions(self.report, [], True, None, self.status, current)
        self.assertNotIn("A2", result["inherited"])
        self.assertNotIn("A7", result["inherited"])
        self.assertIn("A1", result["inherited"])
        self.assertIn("review-product-evidence", result["holds"]["update"])
        self.assertEqual(gate.acceptances('| A1 安装 | 通过 | 过期 |\n'), {})

    def test_open_defect_stops_delivery_but_not_diagnostics(self):
        status = self.status.replace("无当前阻断缺陷", "待解决的实际缺陷")
        decision = gate.decisions(self.report, [], True, None, status, status)
        self.assertIn("check-open-defects", decision["holds"]["candidate"])
        self.assertEqual(decision["holds"]["development"], [])

    def test_conflicting_evidence_is_never_silently_inherited(self):
        with self.assertRaises(ValueError):
            gate.acceptances(self.status.replace("| A1 能力", "| A1 安装 | 待解决 | 老故障 |\n| A1 能力"))

    def test_zero_exit_code_with_false_powershell_result(self):
        name = "installer/tests/test-model-plan.ps1"
        self.report.update(tests=[name], checks=[dict(test=name, returncode=0, status="passed",
                                                      detail="not an assertion")])
        with self.assertRaises(ValueError):
            gate.validate_jobs(self.report, {name})

    def test_remote_requires_exact_assets_and_unpublished_target(self):
        files = {"test.zip": "a"*64}
        remote = dict(draft=True, prerelease_checked=True, source_commit="c"*40, branch="maintenance/fix",
                      url="https://github.com/axajn01-glitch/videoenging-community/releases/tag/untagged-123",
                      attachments=files, head_verified=True)
        def check():
            gate.check_remote(remote, files, "c"*40, "maintenance/fix")
        check()
        for changes in [dict(draft=False), dict(prerelease_checked=False), dict(source_commit="a"*40),
                        dict(head_verified=False), dict(url="https://example.org/untagged-123"),
                        dict(attachments=dict(files, private="b"*64)), dict(attachments={}),
                        dict(attachments={"test.zip": "b"*64})]:
            with self.subTest(changes), patch.dict(remote, changes), self.assertRaises(ValueError):
                check()

    def test_delta_digest_and_reconstructed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new, delta, index = [Path(tmp) / k for k in ("a.zip", "b.zip", "x.vdelta", "SHA256-DELTA.txt")]
            old.write_bytes(b"original")
            new.write_bytes(b"updated")
            delta.write_bytes(gate.delta.encode(old.read_bytes(), new.read_bytes()))
            index.write_text("".join(f"{gate.ci.digest(p)}  {p.name}\n" for p in (old, new, delta)), encoding="utf8")
            self.assertEqual(len(gate.check_delta(old, new, delta, index)), 2)
            delta.write_bytes(delta.read_bytes()[:-1])
            with self.assertRaises(ValueError):
                gate.check_delta(old, new, delta, index)

    def test_delivery_requires_verified_controls_despite_old_success(self):
        selected = gate.ci.expected_tests(["README.md"], True, True, True)
        self.assertTrue(gate.LOCAL_CONTROLS <= selected)
        checks = [dict(test=name, status="passed") for name in gate.LOCAL_CONTROLS]
        self.assertEqual(gate.control_evidence(dict(checks=checks)), sorted(gate.LOCAL_CONTROLS))
        with self.assertRaises(ValueError):
            gate.control_evidence(dict(checks=checks[1:]))
        for item in checks:
            with patch.dict(item, status="partial"), self.assertRaises(ValueError):
                gate.control_evidence(dict(checks=checks))

    def test_public_and_existing_use_do_not_share_permission(self):
        current = self.status + "".join(
            f"| {key} | 已完成并通过 | 已核实范围 |\n" for key in ("H3-V2", "H3-V4"))
        current += "| H3-V5 | 当前发行阻碍 | 举报入口仅对私库成员可用 |\n"
        decision = gate.decisions(self.report, [], True, "receipt", self.status, current)
        self.assertEqual(decision["holds"]["update"], [])
        self.assertEqual(decision["holds"]["preview"], ["H3-V5"])
        self.assertFalse(decision["publication_authorized"])

    def test_receipt_duplicate_keys_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "receipt.json"
            file.write_text('{"draft":true,"draft":false}', encoding="utf-8")
            with self.assertRaises(ValueError):
                gate.load(file)

    def test_licence_prompt_and_offline_attribution_match_notice(self):
        ui = (ROOT/"installer/setup-ui.ps1").read_text(encoding="utf-8-sig")
        web = (ROOT/"web/index.html").read_text(encoding="utf-8")
        direct = (ROOT/"installer/licenses/DIRECT.txt").read_text(encoding="utf-8-sig")
        for phrase in ("hf-mirror.com", "modelscope.cn", "仅从上游"):
            self.assertIn(phrase, ui)
            self.assertIn(phrase, direct)
        for phrase in ("第 V 节", "附件 A", "欧盟、英国、韩国和美国", "输出"):
            self.assertTrue(all(phrase in body for body in (ui, web, direct)), phrase)
        self.assertIn("statement=$u.Consent.Text", ui)
        self.assertIn("upstream_only=[bool]$u.Upstream.Checked", ui)
        box = web.split('<details class="model-license">')[1].split("</details>")[0]
        for model in ("MiniMax H3", "MiniMax-H3-Image"):
            self.assertIn(model, box)
        self.assertNotRegex(box, r"(?i)https?:|on(?:click|load)|script|iframe")
        self.assertIn('id="projects"', web)
        self.assertIn('id="profile-button"', web)
