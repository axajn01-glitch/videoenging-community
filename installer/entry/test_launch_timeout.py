"""Windows startup verification. No installed app, workspace, network or GPU."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

if os.name != 'nt':
    raise unittest.SkipTest('Windows only')

with patch.object(sys, 'path', [str(Path(__file__).resolve().parent), *sys.path]):
    import daily
    import entry_txn


class VerifyLaunch(unittest.TestCase):
    def setUp(self):
        self.root = Path('C:/fixture/slot')
        self.active = dict(manifest='a' * 64, channel='stable', version=daily.VERSION,
                           workspace='C:/fixture/workspace')
        self.initial = dict(self.active, root=str(self.root), process=123,
                            started='10001', port=51000)
        self.status = dict(managed=True, current=True, retired=False, busy=False,
                           workspace=self.active['workspace'], workspace_id='w', running=self.active)
        self.report = {}

    def verify(self, *, existing=False, replacement=None, code=0):
        second = replacement or self.initial
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, LOCALAPPDATA='C:/fixture/local'))
            stack.enter_context(patch.object(daily, 'read',
                                             side_effect=[self.initial] * 2 + [second] * 2))
            stack.enter_context(patch.object(daily, '_stopped', return_value=False))
            stack.enter_context(patch.object(daily, 'get',
                                             side_effect=[self.status, [{'id': 'p'}], self.status]))
            self.launch = stack.enter_context(patch.object(daily, 'run_bounded',
                                              return_value=subprocess.CompletedProcess([], code)))
            daily.confirm(self.root, self.active, ['p'], 'w', self.report, already_running=existing)

    def test_existing_service_only_relaunches_once(self):
        self.verify(existing=True)
        self.launch.assert_called_once()
        call = self.launch.call_args
        self.assertEqual(call.args[0], [str(self.root / 'VIDEOENGINE.exe')])
        self.assertEqual(call.kwargs['timeout'], 35)
        self.assertEqual(call.kwargs['env']['VIDEOENGINE_NO_BROWSER'], '1')
        self.assertFalse(call.kwargs.get('capture'))
        self.assertEqual(self.report['projects_matched'], 1)
        self.assertTrue(self.report['service_reused'])

    def test_replacement_between_launches_is_rejected(self):
        for key, value in [('process', 124), ('started', '10002'), ('port', 51001)]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(entry_txn.EntryError, '服务未复用'):
                    self.verify(replacement={**self.initial, key: value})
                self.assertEqual([c.kwargs['timeout'] for c in self.launch.call_args_list], [150, 35])
                self.assertNotIn('service_reused', self.report)

    def test_failed_launch_is_not_retried(self):
        with self.assertRaisesRegex(entry_txn.EntryError, '失败'):
            self.verify(code=1)
        self.launch.assert_called_once()
        self.assertNotIn('managed_stable_http', self.report)

    def test_http_deadline_is_independent_of_request_progress(self):
        release = threading.Event()
        try:
            with patch.object(daily, '_request', side_effect=lambda *_: release.wait(4)):
                start = time.monotonic()
                with self.assertRaisesRegex(entry_txn.EntryError, '超时'):
                    daily.get(51000, '/api/release', timeout=0.10)
                self.assertLess(time.monotonic() - start, 2)
        finally:
            release.set()


class ChildDeadline(unittest.TestCase):
    def test_readable_partial_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'receipt.json'
            state = dict(passed=False)
            save = daily.checkpoint_writer(path, state)
            save('begin')
            self.assertFalse(daily.read(path)['passed'])
            state['entry'] = dict(state='new')
            save('reuse')
            self.assertEqual(daily.read(path), state)
            with self.assertRaises(FileExistsError):
                daily.checkpoint_writer(path, {})('begin')
            self.assertEqual(daily.read(path)['stage'], 'reuse')

    def test_launcher_does_not_wait_for_child_output_eof(self):
        # A service inherits standard handles and outlives the launcher.
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'done'
            sentinel = "import time,pathlib,sys;time.sleep(2);pathlib.Path(sys.argv[1]).touch()"
            launcher = ("import subprocess,sys;"
                        "subprocess.Popen([sys.executable,'-I','-B','-c',sys.argv[1],sys.argv[2]],"
                        "close_fds=False,creationflags=subprocess.CREATE_NO_WINDOW)")
            result = entry_txn.run_bounded([sys.executable,'-I','-B','-c',launcher,sentinel,str(marker)],
                                           timeout=4, label='inherited handles')
            self.assertEqual(result.returncode, 0)
            self.assertFalse(marker.exists())
            limit = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < limit:
                time.sleep(0.05)
            self.assertTrue(marker.exists())

    def test_sleeping_python_is_terminated(self):
        start = time.monotonic()
        with self.assertRaisesRegex(entry_txn.EntryError, '超时'):
            entry_txn.run_bounded([sys.executable, '-I', '-B', '-c', 'import time; time.sleep(6)'],
                                  timeout=0.25, label='deadline test')
        self.assertLess(time.monotonic() - start, 4)

    def test_capture_returns_both_streams_and_code(self):
        code = "import sys; print('out'); print('err',file=sys.stderr); sys.exit(3)"
        result = entry_txn.run_bounded([sys.executable, '-I', '-B', '-c', code],
                                       timeout=5, label='capture test', capture=True)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr.strip()),
                         (3, b'out', b'err'))


if __name__ == '__main__':
    unittest.main()
