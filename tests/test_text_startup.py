"""Exercise text-service ownership without a network, model or subprocess."""

import unittest
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

from videoengine import planner


class TextStartup(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(planner, "_process", None))
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.enterContext(patch.object(Path, "mkdir"))
        self.enterContext(patch.object(Path, "open", mock_open()))
        self.ready = self.enterContext(patch.object(planner, "_available", return_value=False))
        self.popen = self.enterContext(patch.object(planner.subprocess, "Popen"))
        self.child = self.popen.return_value
        self.child.poll.return_value = None
        clock = self.enterContext(patch.object(planner, "time"))
        clock.monotonic.side_effect = [0, 1, 74.9, 75]

    def test_timeout_reaps_new_child(self):
        with self.assertRaisesRegex(RuntimeError, "仍未就绪"):
            planner.ensure_service()
        self.assertEqual(self.ready.call_count, 3)
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=5)
        self.assertIsNone(planner._process)

    def test_invalid_handshake_reaps_new_child(self):
        self.ready.side_effect = [False, RuntimeError("wrong model")]
        with self.assertRaisesRegex(RuntimeError, "wrong model"):
            planner.ensure_service()
        self.child.terminate.assert_called_once_with()
        self.assertIsNone(planner._process)

    def test_failed_cleanup_preserves_handle(self):
        self.child.terminate.side_effect = PermissionError()
        with self.assertRaisesRegex(RuntimeError, "请勿重复启动"):
            planner.ensure_service()
        self.assertIs(planner._process, self.child)

    def test_existing_child_unavailable_does_not_get_terminated(self):
        prior = planner._process = Mock()
        prior.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, "仍未就绪"):
            planner.ensure_service()
        self.popen.assert_not_called()
        prior.terminate.assert_not_called()
        self.assertIs(planner._process, prior)

    def test_external_service_is_reused(self):
        self.ready.return_value = True
        planner.ensure_service()
        self.popen.assert_not_called()

    def test_success_preserves_cpu_model_and_idle_sleep(self):
        self.ready.side_effect = [False, True]
        planner.ensure_service()
        args = self.popen.call_args.args[0]
        self.assertEqual(Path(args[args.index("--model") + 1]).name, "Qwen3-4B-Q4_K_M.gguf")
        self.assertEqual(args[args.index("--sleep-idle-seconds") + 1], "25")
        self.assertEqual(args[args.index("--n-gpu-layers") + 1], "0")
        self.child.terminate.assert_not_called()
        self.assertIs(planner._process, self.child)
