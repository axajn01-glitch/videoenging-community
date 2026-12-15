"""Windows only. Real Win32 handles and filesystem operations, isolated folders."""
import ctypes as c
from ctypes import wintypes as wt
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

if os.name != 'nt':
    raise unittest.SkipTest('Windows only')
_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))
try:
    import entry_txn as e
finally:
    sys.path.pop(0)


def write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(obj if isinstance(obj, bytes) else e._encode(obj))


def mock_shortcut(p, make=None):
    if make is not None:
        write(p, dict(target=str(make / 'VIDEOENGINE.exe'), args='', cwd=str(make)))
    return e._obj(e._read(p))


def current_process():
    times = (wt.FILETIME * 4)()
    assert e._KERNEL.GetProcessTimes(wt.HANDLE(-1), *(c.byref(t) for t in times))
    started = (times[0].dwHighDateTime << 32) + times[0].dwLowDateTime + 504911232000000000
    return dict(process=os.getpid(), started=str(started), port=51942)


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='切换 隔离-', dir=_here)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.old, self.new = self.home / 'old', self.home / 'new'
        self.bak = self.home / 'rollback'
        self.main = self.home / 'Programs/VIDEOENGINE.lnk'
        self.desk = self.home / 'Desktop/VIDEOENGINE.lnk'
        self.reg = self.home / 'user/releases'
        self.stable = self.reg / 'stable.json'
        self.running = self.reg / 'running-stable.json'
        self.main.parent.mkdir()
        self.desk.parent.mkdir()
        self.enterContext(patch.object(e, '_locations', return_value=(self.main, self.desk, self.reg)))
        if self._testMethodName != 'test_windows_shell_links':
            self.enterContext(patch.object(e, '_shortcut', side_effect=mock_shortcut))
        self.legacy, self.next = 'a' * 64, 'b' * 64
        self.cache = self.old / 'versions' / self.legacy[:24] / 'cache'
        self.cache.mkdir(parents=True)
        for rel in ('setup.lock', 'launch.lock', 'workspace/workspace.lock', 'recovery/instance.lock'):
            write(self.old / rel, b'0')
        write(self.old / 'workspace/workspace.sqlite3', b'not opened by this module')
        write(self.old / 'workspace/workspace-id.json', {'id': '1' * 32})
        write(self.old / 'recovery/active.json', {'id': '1' * 32, 'home': str(self.old / 'workspace')})
        self.install(self.old, self.legacy)
        e._check_link(self.main, self.old, make=True)
        self.menu_before = self.main.read_bytes()

    def install(self, root, sha):
        slot = 'versions/' + sha[:24]
        a = dict(version='1.6-step7', slot=slot, gpu_uuid='GPU-TEST')
        if root == self.new:
            a.update(manifest=sha, channel='stable', version='1.6.5-rc.1+local',
                     workspace=str(self.old / 'workspace'), recovery=str(self.old / 'recovery'),
                     cache=str(self.cache), profile='standard-cu130')
        write(root / 'active.json', a)
        write(root / slot / 'install-receipt.json', dict(root=str(root / slot), manifest=sha, version=a['version']))
        write(root / 'VIDEOENGINE.exe', b'no executable or invocation')
        write(root / 'installer/open.ps1', b'no execution')
        return a

    def guard(self):
        return e.Guard(self.old, self.new, self.bak, self.legacy, self.next)

    def test_windows_shell_links(self):
        e._check_link(self.desk, self.old, make=True)
        desk = self.desk.read_bytes()
        with self.guard() as g:
            self.assertEqual('old', g.inspect())
            self.install(self.new, self.next)
            self.assertEqual('new', g.activate()['state'])
            self.assertFalse(self.desk.exists())
            self.assertEqual(self.cache, Path(e._obj(self.stable.read_bytes())['cache']))
            e._check_link(self.main, self.new)
        with self.guard() as g:
            self.assertEqual('new', g.inspect())
            self.assertEqual('old', g.rollback()['state'])
        self.assertEqual(self.menu_before, self.main.read_bytes())
        self.assertEqual(desk, self.desk.read_bytes())
        self.assertFalse(self.stable.exists())

    def test_locks(self):
        with self.guard() as g:
            self.assertEqual('old', g.inspect())
            for p in (self.old / 'setup.lock', self.old / 'launch.lock',
                      self.old / 'workspace/workspace.lock', self.old / 'recovery/instance.lock',
                      self.reg / 'stable-switch.lock', self.reg / 'stable-install.lock'):
                with self.assertRaises(PermissionError):
                    p.read_bytes()
        self.assertEqual(b'0', (self.old / 'workspace/workspace.lock').read_bytes())

    def test_existing_registry_restore_on_failure(self):
        original = e._activation(self.old, self.legacy, True)
        original.pop('initialized')
        prior = b'\xef\xbb\xbf' + json.dumps(original, indent=4).encode()
        write(self.stable, prior)
        with self.assertRaisesRegex(ValueError, 'injected'):
            with self.guard() as g:
                self.install(self.new, self.next)
                g.activate()
                raise ValueError('injected')
        self.assertEqual(prior, self.stable.read_bytes())
        self.assertEqual(self.menu_before, self.main.read_bytes())

    def test_partial_io_and_resume(self):
        self.install(self.new, self.next)
        with self.guard() as g:
            real = e._replace

            def failing(p, old, new):
                if p == self.main and new != self.menu_before:
                    raise PermissionError()
                real(p, old, new)

            with patch.object(e, '_replace', side_effect=failing):
                with self.assertRaises(PermissionError):
                    g.activate()
            self.assertEqual('old', g.inspect())
            self.assertFalse(self.stable.exists())
            # Simulate interruption between two atomic renames, without a service.
            write(self.stable, g._plan()[0][1])
        with self.guard() as g:
            self.assertEqual('partial', g.inspect())
            g.activate()
            self.assertEqual('new', g.inspect())
        with self.guard() as g:
            self.assertEqual('new', g.activate()['state'])
            g.rollback()
            self.assertEqual('old', g.rollback()['state'])
        self.assertEqual(self.menu_before, self.main.read_bytes())

    def test_running_or_exited(self):
        proc = current_process()
        self.assertFalse(e._stopped(proc))
        self.install(self.new, self.next)
        with self.guard() as g:
            g.activate()
        record = dict(proc, channel='stable', root=str(self.new), manifest=self.next)
        write(self.running, record)
        with self.assertRaises(e.EntryError), self.guard():
            self.fail()
        record.update(started='101')  # PID reused
        write(self.running, record)
        with self.guard() as g:
            g.rollback()
        self.assertFalse(self.running.exists())
        self.assertEqual(1, len(list(self.bak.glob('exited-*.json'))))

    def test_live_inspection_never_replaces_or_unlocks(self):
        self.install(self.new, self.next)
        with self.guard() as g:
            g.activate()
        record = dict(current_process(), channel='stable', root=str(self.new), manifest=self.next)
        write(self.running, record)
        with e.ExitStack() as stack:
            e._lock(stack, self.old / 'workspace/workspace.lock', byte=True)
            self.assertEqual(self.guard().verify_running_entry(), e._obj(self.stable.read_bytes()))
            with self.assertRaises(PermissionError):
                (self.old / 'workspace/workspace.lock').read_bytes()
            write(self.main, b'edited')
            with self.assertRaises(e.EntryError):
                self.guard().verify_running_entry()
            self.assertEqual(self.main.read_bytes(), b'edited')
        self.assertEqual(record, e._obj(self.running.read_bytes()))

    def test_redirect_or_wrong_install(self):
        a = self.install(self.new, self.next)
        for key, val in (('cache', str(self.home)), ('channel', 'preview'),
                         ('workspace', str(self.home)), ('gpu_uuid', 'different')):
            write(self.new / 'active.json', {**a, key: val})
            with self.assertRaises(e.EntryError), self.guard() as g:
                g.activate()
        self.assertEqual(self.menu_before, self.main.read_bytes())
        write(self.stable, {'manifest': self.next})
        with self.assertRaises(e.EntryError), self.guard() as g:
            g.inspect()
        self.assertEqual({'manifest': self.next}, e._obj(self.stable.read_bytes()))

    def test_tamper_and_later_shortcut(self):
        self.install(self.new, self.next)
        with self.guard() as g:
            g.activate()
        orig = self.main.read_bytes()
        write(self.main, b'another user edit')
        with self.assertRaises(e.EntryError), self.guard() as g:
            g.rollback()
        self.assertEqual(b'another user edit', self.main.read_bytes())
        write(self.main, orig)
        journal = self.bak / 'entry-before-after.json'
        obj = e._obj(journal.read_bytes())
        obj['files'][0][0] = 'YWJj'
        write(journal, obj)
        with self.assertRaises(e.EntryError), self.guard() as g:
            g.rollback()
        self.assertEqual(orig, self.main.read_bytes())


if __name__ == '__main__':
    unittest.main(verbosity=2)
