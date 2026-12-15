"""Service launch and cleanup without starting a model, GPU or server."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from videoengine import h3


class RuntimeStartup(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = Path(folder.name)
        self.log = self.service / "service.log"
        self.enterContext(patch.dict(os.environ, VIDEOENGINE_COMFY_FILES=""))
        self.enterContext(patch.dict(h3._started_services, clear=True))
        self.enterContext(patch.object(h3, "LocalComfy"))
        self.socket = self.enterContext(patch.object(h3.socket, "socket")).return_value.__enter__.return_value
        self.socket.connect_ex.return_value = 1
        self.system = self.enterContext(patch.object(h3, "_system"))
        self.popen = self.enterContext(patch.object(h3.subprocess, "Popen"))
        self.child = self.popen.return_value
        self.child.poll.return_value = None
        self.enterContext(patch.object(h3.time, "sleep"))

    def connect(self, nodes=h3.NODES):
        return h3.connect_runtime(8211, self.service, None, {}, nodes)

    def test_timeout_stops_only_new_process_for_video_editor_and_ming(self):
        for nodes in (h3.NODES, ["ComfyUI-ClipProj"], ()):
            with self.subTest(nodes=nodes), patch.object(h3.time, "monotonic", side_effect=[0, 1, 241]):
                self.child.reset_mock()
                self.system.side_effect = OSError()
                with self.assertRaisesRegex(RuntimeError, "启动超时"):
                    self.connect(nodes)
                self.child.terminate.assert_called_once_with()
                self.child.wait.assert_called_once_with(timeout=5)
                self.child.kill.assert_not_called()

    def test_failed_handshake_with_delayed_exit_escalates_then_reaps(self):
        self.system.side_effect = RuntimeError("version mismatch")
        self.child.wait.side_effect = [subprocess.TimeoutExpired("worker", 5), 1]
        with self.assertRaisesRegex(RuntimeError, "version mismatch"):
            self.connect()
        self.child.terminate.assert_called_once_with()
        self.child.kill.assert_called_once_with()
        self.assertEqual(self.child.wait.call_count, 2)

    def test_external_port_is_never_stopped(self):
        self.socket.connect_ex.return_value = 0
        self.system.side_effect = RuntimeError("busy")
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.connect()
        self.popen.assert_not_called()
        self.child.terminate.assert_not_called()

    def test_success_keeps_new_process(self):
        self.system.side_effect = [OSError(), {"ready": True}]
        with patch.object(h3.time, "monotonic", side_effect=[0, 1, 2]):
            self.assertEqual(self.connect()[1], {"ready": True})
        self.child.terminate.assert_not_called()
        self.child.kill.assert_not_called()

    def test_monitor_only_follows_a_verified_live_child_of_this_workbench(self):
        self.system.return_value = {"ready": True}
        first = self.connect()[0]
        self.assertIs(first.runtime_process, self.child)
        self.child.args = self.popen.call_args.args[0]
        self.socket.connect_ex.return_value = 0
        with patch.object(h3, "LocalComfy", side_effect=lambda *_: Mock()) as factory:
            self.assertIs(self.connect()[0].runtime_process, self.child)
            self.assertNotIn("runtime_process", vars(self.connect(())[0]))
            self.child.poll.return_value = 1
            self.assertNotIn("runtime_process", vars(self.connect()[0]))
            self.assertEqual(factory.call_count, 3)
        self.popen.assert_called_once()
        self.child.terminate.assert_not_called()

    def test_exit_classifies_only_new_log_without_disclosing_content(self):
        self.log.write_bytes(b"[WinError 206] old path\n")
        self.system.side_effect = OSError()
        self.child.poll.return_value = 1

        def launch(*args, **kwargs):
            kwargs["stdout"].write(b"ImportError: DLL load failed. [WinError 126] private-path\n")
            return self.child

        self.popen.side_effect = launch
        with self.assertRaisesRegex(RuntimeError, "退出码 1.*DLL.*WinError 126") as exc:
            self.connect()
        self.assertNotIn("private-path", str(exc.exception))
        self.assertNotIn(str(self.service), str(exc.exception))
        self.child.terminate.assert_not_called()
        self.assertEqual(h3._startup_hint(self.log, self.log.stat().st_size), "")

    def test_unreadable_or_unrecognized_log_keeps_error_generic(self):
        self.assertEqual(h3._startup_hint(self.log, 0), "")
        self.log.write_bytes(b"[WinError 206]" + b" " * 20_000 + b"\xff")
        self.assertEqual(h3._startup_hint(self.log, 0), "")

    def test_unconfirmed_cleanup_warns_against_duplicate_process(self):
        child = Mock(pid=123)
        child.poll.return_value = None
        child.terminate.side_effect = PermissionError()
        with self.assertRaisesRegex(RuntimeError, "123.*请勿重复启动"):
            h3._stop_starting_child(child)
