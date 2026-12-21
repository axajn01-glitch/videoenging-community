"""Offline contracts for writer selection, service lifecycle and transport adapters."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from videoengine import planner, writer_model as models
from tools import writer_eval


class WriterTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.cache = Path(tmp)
        (self.cache / "runtime").mkdir()
        for name in ("llama-completion.exe", "llama-server.exe"):
            (self.cache / "runtime" / name).touch()
        self.child = Mock()
        self.child.poll.return_value = None
        self.launch = self.enterContext(patch.object(subprocess, "Popen", return_value=self.child))
        self.run_child = self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("Unexpected")))
        self.request = self.enterContext(patch.object(planner, "_request", side_effect=AssertionError("Unexpected")))
        for key in ("CACHE", "SERVICE", "MODEL", "_writer", "_process", "ENDPOINT",
                    "_trial_transport", "PORT", "_active_calls"):
            self.enterContext(patch.object(planner, key, getattr(planner, key)))
        planner._process = None

    def start_trial(self, transport):
        with patch.object(models, "verify_trial") as verified:
            planner.configure_writer_trial(models.TARGET, self.cache, self.cache / "run", 28194, transport)
            verified.assert_called_once_with(self.cache.resolve(), models.TARGET)
        (self.cache / models.TARGET.filename).touch()

    def test_original_pin_matches_installer(self):
        manifest = json.loads((planner.ROOT / "installer/models.json").read_bytes())
        original = next(f for f in manifest["files"] if f["path"].endswith(models.DEFAULT.filename))
        self.assertEqual((original["source"], original["revision"], original["sha256"], original["bytes"]),
                         (models.DEFAULT.source, models.DEFAULT.revision, models.DEFAULT.sha256, models.DEFAULT.size))
        self.assertNotIn(models.TARGET.filename, str(manifest))
        self.assertEqual(planner.MODEL, models.DEFAULT.alias)

    def test_refuse_unverified_runtime_and_unknown_profile_before_startup(self):
        for model in (models.TARGET, replace(models.TARGET, name="other")):
            with self.assertRaises((OSError, ValueError)):
                planner.configure_writer_trial(model, self.cache, self.cache / "run", 28194, "http")
        self.assertEqual(planner.MODEL, models.DEFAULT.alias)
        self.assertIsNone(planner._trial_transport)
        self.request.assert_not_called()
        self.launch.assert_not_called()
        self.run_child.assert_not_called()

    def test_wrong_size_and_tampering(self):
        weight = self.cache / "dummy"
        tiny = replace(models.TARGET, size=3, sha256=hashlib.sha256(b"abc").hexdigest())
        for contents in (b"a", b"xyz"):
            weight.write_bytes(contents)
            with self.assertRaises(ValueError):
                models._checked_size_and_digest(weight, tiny)
        weight.write_bytes(b"abc")
        models._checked_size_and_digest(weight, tiny)

    def test_http_owns_child_and_reuses_then_releases(self):
        self.start_trial("http")
        online = {"data": [{"id": planner.MODEL}]}
        result = {"choices": [{"message": {"content": '{"x":1}'}, "finish_reason": "stop"}]}
        self.request.side_effect = [TimeoutError(), online, result, online, result]
        for _ in range(2):
            self.assertEqual(planner._complete("导演", [planner._user("增加一镜")], {}, 20), {"x": 1})
        args = self.launch.call_args.args[0]
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(args[args.index("--model")+1], str(planner.CACHE / models.TARGET.filename))
        for key, value in {"--host": "127.0.0.1", "--reasoning": "off", "--n-gpu-layers": "0",
                           "--sleep-idle-seconds": "25", "--ctx-size": "8192", "--parallel": "1"}.items():
            self.assertEqual(args[args.index(key)+1], value)
        self.assertIn("--offline", args)
        self.assertEqual(planner.ENDPOINT, "http://127.0.0.1:28194")
        payload = self.request.call_args.args[1]
        self.assertEqual(payload["model"], models.TARGET.alias + "-trial")
        self.assertFalse(payload["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertTrue(planner.release_text_service())
        self.child.terminate.assert_called_once()
        self.assertFalse(planner.release_text_service())

    def test_trial_rejects_external_even_if_alias_matches(self):
        self.start_trial("http")
        for name in (planner.MODEL, models.DEFAULT.alias):
            self.request.side_effect = [{"data": [{"id": name}]}]
            with self.assertRaises(RuntimeError):
                planner.ensure_service()
        self.launch.assert_not_called()
        self.assertFalse(planner.release_text_service())

    def test_stdio_non_thinking_template_and_transport(self):
        self.start_trial("stdio")

        def check(args, **kwargs):
            self.assertIn("--offline", args)
            self.assertIn("--no-conversation", args)
            self.assertEqual(args[args.index("--n-gpu-layers")+1], "0")
            self.assertEqual(args[args.index("--ctx-size")+1], "8192")
            self.assertEqual(Path(args[args.index("--model")+1]).name, models.TARGET.filename)
            self.assertEqual(Path(args[args.index("--file")+1]).read_text("utf8"),
                             "<|im_start|>system\n导演<|im_end|>\n<|im_start|>assistant\n原文<|im_end|>\n"
                             "<|im_start|>user\n加一镜<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
            self.assertEqual(json.loads(Path(args[args.index("--json-schema-file")+1]).read_bytes()),
                             {"type": "object"})
            return subprocess.CompletedProcess(args, 0, b'{"x":1}[end of text]')

        self.run_child.side_effect = check
        turns = [dict(role="assistant", content="<think>unused</think>\n原文"), planner._user(" 加一镜 ")]
        self.assertEqual(planner._complete("导演", turns, {"type": "object"}, 30), {"x": 1})
        self.request.assert_not_called()
        self.assertFalse(planner.release_text_service())
        (self.cache / models.TARGET.filename).unlink()
        (self.cache / models.DEFAULT.filename).touch()
        with self.assertRaises(RuntimeError):
            planner._complete("导演", turns, {}, 30)
        self.assertEqual(self.run_child.call_count, 1)

    def test_inflight_or_external_process_never_stopped(self):
        planner._process = self.child

        def fail(*args, **kw):
            self.assertFalse(planner.release_text_service())
            with self.assertRaisesRegex(RuntimeError, "文字"):
                planner.release_text_service(require_idle=True)
            raise TimeoutError()
        with patch.object(planner, "_perform_completion", side_effect=fail):
            with self.assertRaises(TimeoutError):
                planner._complete("导演", [], {}, 1)
        self.assertEqual(planner._active_calls, 0)
        self.child.terminate.assert_not_called()
        self.child.terminate.side_effect = PermissionError()
        with self.assertRaises(RuntimeError):
            planner.release_text_service()
        self.assertIs(planner._process, self.child)


class WriterTrialTests(unittest.TestCase):
    def test_preflight_no_model_and_no_network(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch("sys.argv", ["writer_eval.py", "--cache", folder]), \
                patch.object(writer_eval, "run") as trial, \
                patch.object(writer_eval, "active_interfaces") as adapters, \
                patch("builtins.print") as output:
            self.assertEqual(writer_eval.main(), 1)
        info = json.loads(output.call_args.args[0])
        self.assertGreaterEqual(info["dataset_size"], 60)
        self.assertIn(models.TARGET.filename, info["missing"])
        trial.assert_not_called()
        adapters.assert_not_called()

    def test_trial_fails_closed_when_any_nonloopback_interface_is_up(self):
        with patch.object(writer_eval, "active_interfaces", return_value=[{}]), \
                patch.object(planner, "configure_writer_trial") as start:
            with self.assertRaises(RuntimeError):
                writer_eval.run(None, {}, {})
        start.assert_not_called()

    def test_rejected_proposal_counts_as_failure_without_hiding_later_independent_cases(self):
        from types import SimpleNamespace
        keys = ["22", "23"]
        for exc, unrun in [(planner.DraftEditRejected("重复镜头"), []),
                           (RuntimeError("服务不可用"), ["23"])]:
            with self.subTest(error=type(exc)), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "trial"
                args = SimpleNamespace(output=target, transport="http", cache=Path(tmp), port=28194,
                                       max_calls=2, profile=models.TARGET, run=keys)
                rows = writer_eval.cases()
                with patch.object(writer_eval, "require_offline"), patch.object(writer_eval, "monitor"), \
                        patch.object(planner, "configure_writer_trial", return_value={}), \
                        patch.object(planner, "release_text_service", return_value=True), \
                        patch.object(writer_eval, "execute", side_effect=[exc, {}]), \
                        patch.object(writer_eval, "check_edit", return_value=dict(scope_ok=True, unintended=0)):
                    self.assertEqual(writer_eval.run(args, rows, {}), 1)
                summary = json.loads((target / "summary.json").read_bytes())
                self.assertEqual(summary["failed"], 1)
                self.assertEqual(summary["unrun"], unrun)
                self.assertEqual((target / "23.json").exists(), not unrun)

    def test_satisfied_request_is_separate_from_edits_and_does_not_count_as_deleting(self):
        rows = writer_eval.cases()
        row = rows["49"]
        answer = writer_eval.execute("49", rows)
        outcome = writer_eval.check_edit(row, answer)
        self.assertEqual(outcome, dict(scope_ok=False, unintended=0, already_satisfied=True))
        summary = writer_eval.stats([dict(expected=row, calls=[], seconds=0, **outcome)], 1)
        self.assertEqual(summary["already_satisfied"], 1)
        self.assertEqual(summary["edits"]["scope_correct"], 0)
        self.assertEqual(summary["model"]["n"], 0)
        changed = dict(row, shots=["空镜。", *row["shots"][1:]])
        self.assertFalse(writer_eval.check_edit(changed, answer).get("already_satisfied"))
        self.assertFalse(writer_eval.check_edit(row, dict(answer, ready=True)).get("already_satisfied"))

    def test_scope_judge_requires_real_change_and_protected_text(self):
        row = writer_eval.cases()["1"]
        answer = dict(ready=True, intent=row, shots=row["shots"] + ["她站起来。"])
        self.assertTrue(writer_eval.check_edit(row, answer)["scope_ok"])
        answer["shots"][0] = "意外改写"
        self.assertEqual(writer_eval.check_edit(row, answer), dict(scope_ok=False, unintended=1))
        answer.update(shots=row["shots"])
        self.assertFalse(writer_eval.check_edit(row, answer)["scope_ok"])

    def test_trace_counts_attempts_and_does_not_convert_rule_passes_to_model_evidence(self):
        trace = writer_eval.Trace(1, planner.threading.Event())
        call = Mock(return_value={"message": {"content": "broken"}})
        with patch.object(writer_eval, "require_offline"):
            trace.record({}, call)
            with self.assertRaises(RuntimeError):
                trace.record({}, call)
        call.assert_called_once()
        result = writer_eval.stats([
            dict(expected={}, calls=trace.calls, seconds=7, scope_ok=False),
            dict(expected={}, calls=[], seconds=0, scope_ok=True),
            dict(expected={}, calls=[{}], seconds=3, scope_ok=True),
        ], 60)
        self.assertEqual(result["malformed_json"], 1)
        self.assertEqual(result["model"]["scope_rate"], .5)
        self.assertEqual(result["rule_only"]["scope_rate"], 1)
        self.assertEqual(result["median_seconds"], 5)
        self.assertEqual(result["p95_seconds"], 7)
        self.assertEqual(result["untested"], 57)
        self.assertIsNone(result["semantic_accuracy"])
