"""Atomic, recoverable per-user stable entry handoff for an existing local install.

The caller authenticates the old and staged app trees, runtimes and manifests.
Use Guard as a context manager. Stage the new side-by-side installation under
the locks, then activate(). Never run setup or a service while holding Guard.
A later Guard with the same backup directory can inspect/resume/roll back.
"""
from __future__ import annotations

from base64 import b64decode, b64encode
from contextlib import ExitStack
import ctypes as c
from ctypes import wintypes as wt
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid

_KERNEL = c.WinDLL("kernel32", use_last_error=True)
_MAX = 4 * 1024**2
_LINK = "VIDEOENGINE.lnk"
_EXE = "VIDEOENGINE.exe"


class EntryError(RuntimeError):
    pass


def run_bounded(argv, *, timeout, label, capture=False, **options):
    """Wait on the direct child handle, never on pipe EOF from a persistent service."""
    started = time.monotonic()
    deadline = started + timeout
    with ExitStack() as files:
        out, err = (files.enter_context(tempfile.TemporaryFile()) if capture else subprocess.DEVNULL
                    for _ in range(2))
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                close_fds=True, **options)
        try:
            while proc.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EntryError(f'{label}超时（{timeout} 秒），仅结束本次调用，保留工作台及日志')
                try:
                    proc.wait(timeout=min(5, remaining))
                except subprocess.TimeoutExpired:
                    print(f'{label}，已等待 {int(time.monotonic()-started)} / {timeout} 秒', flush=True)
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise EntryError(f'{label}未能确认退出，进程 {proc.pid}，请勿重复启动') from exc
        def data(file):
            if not capture:
                return None
            file.seek(0)
            return file.read(65536)
        return subprocess.CompletedProcess(argv, proc.returncode, data(out), data(err))


def _require(ok, msg):
    if not ok:
        raise EntryError(msg)


def _same(x, y):
    return bool(x and y and Path(x).is_absolute() and Path(x) == Path(y))


def _path(p):
    p = Path(p)
    _require(p.is_absolute() and '..' not in p.parts and p.drive.endswith(':')
             and p.resolve() == p, '位置无效或已重定向 ' + p.name)
    return p


def _exists(p):
    try:
        s = p.lstat()
    except FileNotFoundError:
        return False
    _require(not s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
             and stat.S_ISREG(s.st_mode) and s.st_nlink == 1, '入口记录并非普通独立文件 ' + p.name)
    return True


def _read(p):
    _path(p)
    if not _exists(p):
        return None
    with p.open('rb') as f:
        b = f.read(_MAX + 1)
    _require(0 < len(b) <= _MAX, '入口记录大小异常 ' + p.name)
    return b


def _obj(b):
    _require(bool(b), '缺少必要入口记录')
    result = json.loads(b.decode('utf-8-sig'))
    _require(isinstance(result, dict), '入口记录格式异常')
    return result


def _encode(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _digest(b):
    return hashlib.sha256(b).hexdigest()


def _replace(p, old, new):
    """Single name commit. Only our journal's two exact values are eligible."""
    current = _read(p)
    if current == new:
        return
    _require(current == old, '入口已被其他程序修改，已保留 ' + p.name)
    if new is None:
        # This case is used only after the exact prior bytes are journalled.
        p.unlink()
    else:
        tmp = p.with_name('.ve-' + uuid.uuid4().hex + '.tmp')
        with tmp.open('xb') as f:
            try:
                f.write(new)
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            _require(_read(p) == old, '写入前发现入口已变化 ' + p.name)
            move = _KERNEL.MoveFileExW
            move.argtypes = (wt.LPCWSTR, wt.LPCWSTR, wt.DWORD)
            move.restype = wt.BOOL
            # Do not replace an unexpected file when creating a new record.
            if not move(str(tmp), str(p), 8 | int(old is not None)):
                raise c.WinError(c.get_last_error())
        finally:
            tmp.unlink(missing_ok=True)
    _require(_read(p) == new, '入口写入后校验失败 ' + p.name)


def _location(csidl):
    get = c.WinDLL('shell32').SHGetFolderPathW
    get.argtypes = (wt.HWND, c.c_int, wt.HANDLE, wt.DWORD, wt.LPWSTR)
    get.restype = c.c_long
    buf = c.create_unicode_buffer(32768)
    _require(get(None, csidl, None, 0, buf) == 0, '无法取得当前用户的 Windows 目录')
    return _path(buf.value)


def _locations():
    # Same CSIDLs as channels.ps1. Never take a development override into production.
    programs, desktop, local = _location(2), _location(16), _location(28)
    registry = local / 'VIDEOENGINE/releases'
    for key, p in [('PROGRAMS_DIR', programs), ('DESKTOP_DIR', desktop),
                   ('REGISTRY_DIR', registry)]:
        val = os.environ.get('VIDEOENGINE_' + key)
        _require(not val or _same(val, p), '检测到独立测试通道位置，停止正式接管')
    _require(_same(os.environ.get('LOCALAPPDATA'), local), '当前用户的通道目录与系统设置不一致')
    return programs / _LINK, desktop / _LINK, registry


def _lock(stack, p, *, create=False, byte=False):
    _path(p)
    _require(_exists(p) or create, '缺少原安装锁 ' + p.name)
    op = _KERNEL.CreateFileW
    op.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
    op.restype = wt.HANDLE
    # Existing installation lock files are never created or modified.
    h = op(str(p), 0xc0000000 if create else 0x80000000, 0, None, 4 if create else 3, 128, None)
    if h in (None, c.c_void_p(-1).value):
        raise EntryError('无法独占 ' + p.name + '，请等待安装或制作结束并退出工作台')
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _KERNEL.CloseHandle(wt.HANDLE(h))
        raise
    stack.enter_context(os.fdopen(fd, 'rb'))
    if byte:
        _require(os.fstat(fd).st_size >= 1, '原工作区锁文件异常')
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _stopped(record):
    """Check process birth time as well as PID. Access denied is not stale."""
    pid, started, port = (int(record[k]) for k in ('process', 'started', 'port'))
    _require(0 < pid < 2**31 and started > 0 and 0 < port <= 65535, '无法核对工作台启动记录')
    op = _KERNEL.OpenProcess
    op.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    op.restype = wt.HANDLE
    h = op(0x1000, False, pid)
    if not h:
        return c.get_last_error() == 87  # ERROR_INVALID_PARAMETER for a vanished PID
    try:
        times = (wt.FILETIME * 4)()
        if not _KERNEL.GetProcessTimes(wt.HANDLE(h), *(c.byref(t) for t in times)):
            return False
        created = (times[0].dwHighDateTime << 32) + times[0].dwLowDateTime
        code = wt.DWORD()
        if not _KERNEL.GetExitCodeProcess(wt.HANDLE(h), c.byref(code)):
            return False
        return code.value != 259 or created + 504911232000000000 != started
    finally:
        _KERNEL.CloseHandle(wt.HANDLE(h))


def _shortcut(path, make=None):
    # No link is executed. WScript.Shell reads or creates one exact local .lnk.
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$w = New-Object -ComObject WScript.Shell
$s = $w.CreateShortcut($env:VE_ENTRY_FILE)
if ($env:VE_ENTRY_NEW) {
    $s.TargetPath = [IO.Path]::Combine($env:VE_ENTRY_NEW, 'VIDEOENGINE.exe')
    $s.WorkingDirectory = $env:VE_ENTRY_NEW
    $s.Description = 'videoenging'
    $s.Arguments = ''
    $s.Save()
    $s = $w.CreateShortcut($env:VE_ENTRY_FILE)
}
@{target=$s.TargetPath;args=$s.Arguments;cwd=$s.WorkingDirectory}|ConvertTo-Json -Compress
"""
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    env = dict(os.environ, VE_ENTRY_FILE=str(path), VE_ENTRY_NEW=str(make) if make else '')
    call = run_bounded([str(ps), '-NoLogo', '-NonInteractive', '-NoProfile', '-Command', script],
                          env=env, capture=True, label='核对快捷方式', creationflags=subprocess.CREATE_NO_WINDOW,
                          timeout=20)
    _require(not call.returncode, 'Windows 无法读取或写入快捷方式')
    return _obj(call.stdout)


def _check_link(path, root, make=False):
    info = _shortcut(path, root if make else None)
    _require(_same(info.get('target'), root / _EXE) and not info.get('args') and
             (not info.get('cwd') or _same(info['cwd'], root)),
             '现有快捷方式属于不同安装或有自定义参数，已保留')


def _activation(root, sha, original):
    a = _obj(_read(root / 'active.json'))
    slot = 'versions/' + sha[:24]
    _require(a.get('channel', 'stable' if original else '') == 'stable'
             and a.get('manifest', sha if original else '') == sha
             and a.get('slot', '').replace('\\', '/') == slot
             and re.fullmatch(r'[a-zA-Z0-9_.+-]{1,64}', a.get('version', '')),
             '安装记录与目标清单不符')
    rec = _obj(_read(root / slot / 'install-receipt.json'))
    _require(rec.get('manifest') == sha and rec.get('version') == a['version']
             and _same(rec.get('root'), root / slot), '回执与安装槽不一致')
    _require(_exists(_path(root / _EXE)) and _exists(_path(root / 'installer/open.ps1')),
             '缺少工作台启动程序')
    release = dict(root=str(root), slot=slot, channel='stable', manifest=sha, version=a['version'],
                gpu_uuid=a.get('gpu_uuid'), profile=a.get('profile'),
                workspace=a.get('workspace', str(root / 'workspace')),
                recovery=a.get('recovery', str(root / 'recovery')), initialized=True)
    if 'cache' in a:
        _require(not original and a['cache'], '无法再次转接未经验证的共享运行目录')
        release['cache'] = a['cache']
    return release


def _matches(b, expected):
    actual = _obj(b)
    for name in ('root', 'workspace', 'recovery'):
        _require(_same(actual.get(name), expected[name]), '发现另一正式入口或不同工作区')
    for name in ('channel', 'manifest', 'version', 'profile', 'gpu_uuid'):
        _require(actual.get(name) == expected[name], '正式通道版本或硬件配置有变化')
    _require(actual.get('slot', '').replace('\\', '/') == expected['slot'], '正式通道安装槽有变化')
    _require(actual.get('cache') == expected.get('cache'), '现有共享缓存发生变化')


def _pair(a, b):
    return [b64encode(x).decode('ascii') if x is not None else None for x in (a, b)]


class Guard:
    """All operations require the original install/workspace and stable locks."""
    def __init__(self, old_root, new_root, backup_dir, old_sha, new_sha):
        self.old, self.new, self.backup = map(_path, (old_root, new_root, backup_dir))
        self.old_sha, self.new_sha = old_sha, new_sha
        _require(all(re.fullmatch('[0-9a-f]{64}', x) for x in (old_sha, new_sha))
                 and old_sha != new_sha and not self.old.is_relative_to(self.new)
                 and not self.new.is_relative_to(self.old)
                 and not self.backup.is_relative_to(self.old), '必须使用独立的应用位置和备份位置')
        self.main, self.desktop, self.registry = map(_path, _locations())
        self.stable = self.registry / 'stable.json'
        self.running = self.registry / 'running-stable.json'
        self.journal = self.backup / 'entry-before-after.json'
        self.paths = [self.stable, self.main, self.desktop]
        self.stack = None
        self.revert = False

    def __enter__(self):
        _require(self.stack is None, '不允许重复取得入口锁')
        with ExitStack() as locks:
            _lock(locks, self.old / 'setup.lock')
            self.registry.mkdir(parents=True, exist_ok=True)
            for name in ('stable-install.lock', 'stable-switch.lock'):
                _lock(locks, self.registry / name, create=True)
            _lock(locks, self.old / 'launch.lock')
            _lock(locks, self.old / 'recovery/instance.lock', byte=True)
            _lock(locks, self.old / 'workspace/workspace.lock', byte=True)
            self.stack = locks.pop_all()
        try:
            self.original = _activation(self.old, self.old_sha, True)
            self.identity = self._workspace()
            self._idle()
            return self
        except BaseException:
            self._close()
            raise

    def _close(self):
        self.stack.close()
        self.stack = None
        self.revert = False

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.revert and exc_type is not None:
                self.rollback()
        finally:
            self._close()

    def _workspace(self):
        work, rec = self.old / 'workspace', self.old / 'recovery'
        _require(_same(self.original['workspace'], work) and _same(self.original['recovery'], rec),
                 '原工作区已迁移，停止自动切换')
        wid = _obj(_read(work / 'workspace-id.json')).get('id')
        selected = _obj(_read(rec / 'active.json'))
        _require(re.fullmatch('[0-9a-f]{32}', wid or '') and selected.get('id') == wid
                 and _same(selected.get('home'), work) and _exists(_path(work / 'workspace.sqlite3')),
                 '工作区或恢复指针不一致')
        return wid

    def _idle(self):
        _require(self.stack is not None, '需要独占安装锁和工作区锁')
        _require(_read(self.registry / 'stable-pending.json') is None, '检测到另一项未完成的升级')
        for p in (self.old / 'server.json', self.new / 'server.json', self.running):
            raw = _read(p)
            if raw is None:
                continue
            data = _obj(raw)
            _require(_stopped(data), '工作台尚未退出或无法判断进程状态，未停止任何进程')
            if p == self.running:
                _require(data.get('channel') == 'stable' and
                         any(_same(data.get('root'), r) and data.get('manifest') == h
                             for r, h in ((self.old, self.old_sha), (self.new, self.new_sha))),
                         '服务登记属于其他安装，已保留')

    def _target(self):
        release = _activation(self.new, self.new_sha, False)
        for key in ('workspace', 'recovery'):
            _require(_same(release[key], self.original[key]), '新应用必须使用同一原工作区')
        _require(release['gpu_uuid'] == self.original['gpu_uuid']
                 and release['profile'] == (self.original['profile'] or 'standard-cu130'),
                 '硬件配置与原安装不同')
        cache = release.get('cache')
        if cache is not None:
            old_cache = self.old / self.original['slot'] / 'cache'
            _require(_same(cache, old_cache) and _path(old_cache).is_dir(),
                     '共享运行目录不属于已验证的原槽')
        return release

    def _binding(self):
        return dict(schema=1, old=self.original, new_root=str(self.new), new_sha=self.new_sha,
                    paths=list(map(str, self.paths)), workspace_id=self.identity)

    def _plan(self):
        self._idle()
        _require(self._workspace() == self.identity
                 and _activation(self.old, self.old_sha, True) == self.original,
                 '操作期间工作区或原安装已变化')
        return self._journal_pairs()

    def _journal_pairs(self):
        raw = _read(self.journal)
        if raw is None:
            return None
        record = _obj(raw)
        digest = record.pop('sha256', None)
        _require(digest == _digest(_encode(record)) and record['binding'] == self._binding(),
                 '入口备份不完整或与本次安装不一致')
        pairs = [tuple(b64decode(x, validate=True) if x is not None else None for x in pair)
                 for pair in record['files']]
        _require(len(pairs) == 3 and all(len(p) == 2 for p in pairs) and
                 all(pairs[1]) and pairs[0][1] and pairs[2][1] is None,
                 '入口备份格式异常')
        if pairs[0][0] is not None:
            _matches(pairs[0][0], self.original)
        return pairs

    def verify_running_entry(self):
        """Read-only verification. No acquisition of a live workspace's owner locks."""
        _require(self.stack is None and _read(self.registry / 'stable-pending.json') is None,
                 '已有切换操作，暂不复核')
        self.original = _activation(self.old, self.old_sha, True)
        self.identity = self._workspace()
        target = self._target()
        pairs = self._journal_pairs()
        _require(pairs and pairs[0][1] == _encode(target) and
                 all(_read(p) == pair[1] for p, pair in zip(self.paths, pairs)),
                 '当前入口与接管备份不一致，未修改')
        _check_link(self.main, self.new)
        return target

    def _before(self):
        before = [_read(p) for p in self.paths]
        stable, main, desktop = before
        if stable is not None:
            _matches(stable, self.original)
        _require(bool(main), '缺少原开始菜单入口')
        _check_link(self.main, self.old)
        if desktop is not None:
            _check_link(self.desktop, self.old)
        running = _read(self.running)
        if running is not None:
            _require(_obj(running)['manifest'] == self.old_sha, '存在未核实的不同正式服务记录')
        return before

    def _temp_link(self, root, raw=None):
        # No intermediate .lnk is ever visible in Programs or on the Desktop.
        tmp = self.backup / ('temp-' + uuid.uuid4().hex + '.lnk')
        _require(not _exists(tmp), '临时快捷方式已存在')
        try:
            if raw is not None:
                _replace(tmp, None, raw)
            _check_link(tmp, root, make=raw is None)
            return _read(tmp)
        finally:
            tmp.unlink(missing_ok=True)

    def _prepare(self, release):
        before = self._before()
        self.backup.mkdir(parents=True, exist_ok=True)
        _path(self.backup)
        after = [_encode(release), self._temp_link(self.new), None]
        files = [_pair(x, y) for x, y in zip(before, after)]
        record = dict(binding=self._binding(), files=files)
        record['sha256'] = _digest(_encode(record))
        encoded = _encode(record)
        _require(len(encoded) <= _MAX, '快捷方式备份超出安全范围')
        _replace(self.journal, None, encoded)
        return self._plan()

    def inspect(self):
        pairs = self._plan()
        if pairs is None:
            self._before()
            return 'old'
        now = [_read(p) for p in self.paths]
        _require(all(b in pair for b, pair in zip(now, pairs)), '入口已被其他应用修改，已停止')
        if all(b == pair[0] for b, pair in zip(now, pairs)):
            return 'old'
        if all(b == pair[1] for b, pair in zip(now, pairs)):
            return 'new'
        return 'partial'

    def verify(self, expected='new'):
        state = self.inspect()
        _require(expected in ('old', 'new') and state == expected, '日用入口尚未完成切换')
        if state == 'new':
            target = self._target()
            _require(_read(self.stable) == _encode(target), '正式记录与新应用不一致')
            _check_link(self.main, self.new)
        else:
            self._before()
            target = self.original
        return dict(state=state, manifest=target['manifest'], version=target['version'],
                    start_menu=True, desktop_duplicate=_read(self.desktop) is not None,
                    channel='stable', workspace_matches=True, locks=6,
                    journal_sha256=_digest(_read(self.journal)) if _exists(self.journal) else None)

    def activate(self):
        pairs = self._plan()
        release = self._target()
        if pairs is None:
            pairs = self._prepare(release)
        _require(pairs[0][1] == _encode(release), '新应用与已备份的升级记录不同')
        state = self.inspect()
        if state == 'new':
            return self.verify()
        self._temp_link(self.new, pairs[1][1])
        self.revert = True
        try:
            for p, pair in zip(self.paths, pairs):
                _replace(p, *pair)
            return self.verify()
        except BaseException:
            self.rollback()
            raise

    def rollback(self):
        self.revert = False
        pairs = self._plan()
        if pairs is None:
            return self.verify('old')
        self.inspect()  # Never restore over a later update or a user edit.
        for before, _ in pairs[1:]:
            if before is not None:
                self._temp_link(self.old, before)
        running = _read(self.running)
        if running is not None and _obj(running)['manifest'] == self.new_sha:
            # A later launch writes running-stable.json. Retain its exact, now
            # stale record separately. Never stop or signal a running process.
            stale = self.backup / ('exited-' + _digest(running) + '.json')
            _replace(stale, None, running)
            _replace(self.running, running, None)
        for p, (before, after) in reversed(list(zip(self.paths, pairs))):
            _replace(p, after, before)
        return self.verify('old')
