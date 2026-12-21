"""Install the approved upstream projection into an inactive, installer-owned slot only."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import origins
import wheel_source as wheels


class Paused(Exception):
    pass


class RuntimeProgress:
    """A lossy GUI snapshot, independent of the append-only installation receipts."""
    def __init__(self, pause_file):
        self.pause_file = pause_file
        self.session_net = 0
        self.path = None
        if pause_file and pause_file.name == 'pause.requested':
            try:
                self.path = origins._directory(pause_file.parent) / 'transfer.json'
            except (OSError, ValueError):
                pass

    def check_pause(self):
        # Pause at bounded transfer and unpack boundaries, including backoff.
        if self.pause_file and self.pause_file.exists():
            raise Paused()

    def begin(self, name, index, count):
        self.check_pause()
        self.item = dict(scope='runtime', name=name, index=index, count=count, net=0)
        self.state = None
        self.update('check')

    def update(self, state, done=0, total=0, received=0):
        self.session_net += received
        if self.path is None:
            return
        self.item['net'] += received
        now = time.monotonic()
        if state == self.state and now - self.last < 0.5:
            return
        if state != "download":
            self.check_pause()
        self.state, self.last = state, now
        temp = None
        try:
            origins._regular(self.path)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(json.dumps(dict(self.item, state=state, done=done, total=total,
                                             session_net=self.session_net),
                                        ensure_ascii=False).encode('utf-8'))
            os.replace(temp, self.path)
        except (OSError, ValueError):
            # A busy GUI reader or a locked session file must never interrupt a transfer.
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass


def require(ok, what):
    if not ok:
        raise ValueError(what)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2).encode()
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        Path(stream.name).rename(path)  # Windows refuses to replace an existing receipt.
    except BaseException:
        Path(stream.name).unlink(missing_ok=True)
        raise


def verify_recipe(plan_path):
    base = HERE.parent.parent
    require(plan_path.resolve() == base/'runtime-plan.json', 'Unexpected acquisition plan')
    plan = read(plan_path)
    require(plan['format'] == 'direct-v1', 'Incompatible acquisition plan')
    files = {p.relative_to(base).as_posix(): sha(p) for p in HERE.iterdir() if p.is_file()}
    require(all(p.is_file() and p.resolve() == p for p in HERE.iterdir()), 'Unexpected executable directory')
    files['installer/licenses/DIRECT.txt'] = sha(base/'installer/licenses/DIRECT.txt')
    require(files == plan['files'], 'Acquisition file set has changed')
    source = read(base/'installer/build_runtime.lock.json')
    require(source['groups'] == plan['baseline'] and source['archive']['sha256'] ==
            '4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86', 'Runtime baseline mismatch')
    groups = wheels.read_lock()['groups']
    require(set(groups) == {'py311-cu128','cu130','ming-kitchen'} and len(origins.TARGETS)==8
            and set(source['groups']) == set(groups) | set(origins.TARGETS), 'Incomplete runtime')
    for name, item in groups.items():
        original = item.get('original', item)
        require(all(original[key] == value for key, value in source['groups'][name].items()),
                'Wheel group mismatch '+name)
    origins._check_lock()
    return plan, groups


ORIGINAL = "565bab9b3ab7ce81a06f761812f7a775a465cebf20fecf15c9fd39590b6338b8"
GUARDED = "62c78bb5b4cd6a0e9feb6db7a86e151ea83a9f26089581ad347e20a285153ebb"


def compat_evidence(slot):
    # The only supported deviation is the exact, accepted 07-B projection.
    report = read(origins._path(slot, 'state/compat-probe.json'))
    backup = origins._path(slot, 'state/07B-attention-original.py.bak')
    checks = report.get('checks', [])
    require(report.get('profile') == 'compat6-cu128' and report.get('passed') is True and
            report.get('gpu') and report.get('attention_sha256') == {'h3':GUARDED, 'ming':GUARDED}
            and len(checks) == 2 and {item['backend'] for item in checks} == {'h3', 'ming'}
            and all(item['torch'] == '2.10.0+cu128' and item['sdpa'] is True and
                    isinstance(item['w4a8'], (float, int)) and abs(item['w4a8']-256) <= .25 for item in checks)
            and sha(backup) == ORIGINAL, '07-B verification evidence mismatch')
    return bytes.fromhex(ORIGINAL), backup.stat().st_size


def check_group(folder, spec, transfer=None, original=None):
    hashes = {}
    checked = 0
    dirs = [folder]
    while dirs:
        directory = dirs.pop()
        origins._directory(directory)
        for path in directory.iterdir():
            require(origins._regular(path), 'Missing file')
            if path.is_dir():
                dirs.append(path)
            else:
                digest, size = bytes.fromhex(sha(path)), path.stat().st_size
                name = path.relative_to(folder).as_posix()
                if original and name == 'comfy_kitchen/sage_attention.py':
                    require(digest.hex() == GUARDED, '07-B attention guard mismatch')
                    digest, size = original
                hashes[name] = (digest, size)
                if transfer:
                    checked += size
                    transfer.update('check', checked, spec['bytes'])
    return wheels._verify(hashes, spec)


def _extended(path):
    if os.name == 'nt' and len(path.drive) == 2 and path.drive.endswith(':'):
        return Path('\\\\?\\' + str(path))
    return path


def _stage_group(name, spec, destination, downloads, area, offline, progress, transfer):
    # Rebuild only this group. Until all its member and group hashes match,
    # leave the previous contents in place. An interrupted rename is resumable.
    with tempfile.TemporaryDirectory(prefix='ve-', dir=area) as temp:
        staging = Path(temp)
        actual = wheels.install_wheels(staging, downloads, offline=offline, report=progress,
                                       selected={name}, transfer=transfer)
        expected = {key: spec[key] for key in ('files', 'bytes', 'sha256')}
        require(actual == {name: expected}, 'Unqualified staged wheels')
        src = origins._path(staging, spec['root'])
        require(check_group(src, spec, transfer) == expected, 'Staged wheel group differs')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if origins._regular(destination):
            require(destination.is_dir(), 'Unrecognized package destination')
            destination.rename(area / ('damaged-' + uuid.uuid4().hex))
        src.rename(destination)


def promote(cache, downloads, groups, plan_hash, offline, progress, transfer=None, *, repair=False):
    # Use extended paths only after owner and root checks. Never pass these names
    # to extension loaders, subprocess launchers or the workspace registry.
    cache, downloads = _extended(cache), _extended(downloads)
    area = origins._directory(cache.parent/'state')
    state = area/'wheels-ready.json'
    expected = {name:{key:g[key] for key in ('files','bytes','sha256')} for name,g in groups.items()}
    plan = {'sha256':plan_hash, 'groups':expected}
    source = origins._directory(area/'wheels-complete')
    staged_plan = source/'plan.json'
    resumed = origins._regular(state)
    if resumed:
        require(read(state) == plan, 'Wheel installation journal mismatch')
    if origins._regular(staged_plan):
        require(read(staged_plan) == plan, 'Staging plan mismatch')
    else:
        require(not resumed and not source.exists(), 'Unrecognized interrupted stage')
        for spec in groups.values():
            root = origins._path(cache, spec['root'])
            require(not root.exists() or (root.is_dir() and not any(root.iterdir())),
                    'Unrecognized wheel destination')
        # Publish the plan atomically before accepting a single interrupted group.
        with tempfile.TemporaryDirectory(prefix='plan-', dir=area) as temp:
            save(Path(temp)/'plan.json', plan)
            Path(temp).rename(source)
    for index, (name, spec) in enumerate(groups.items(), 1):
        src = origins._path(source, spec['root'])
        dst = origins._path(cache, spec['root'])
        if not resumed or src.is_dir():
            require(not dst.exists() or (dst.is_dir() and not any(dst.iterdir())),
                    'Concurrent update or unrecognized destination')
        current = dst if resumed and not src.exists() else src
        if transfer:
            transfer.begin(name, index, len(groups))
        if current.is_dir():
            try:
                require(check_group(current, spec, transfer) == expected[name], 'Staged wheel group differs')
                continue
            except wheels.GroupMismatch:
                if not repair:
                    raise
                if transfer:
                    transfer.update('repair')
        else:
            require(not current.exists() and (not resumed or repair), 'Missing staged package group')
        _stage_group(name, spec, current, downloads, area, offline, progress, transfer)
    if not resumed:
        save(state, plan)
    # Move groups only after every staged or previously committed group qualified.
    for index, (name, spec) in enumerate(groups.items(), 1):
        src = origins._path(source, spec['root'])
        dst = origins._path(cache, spec['root'])
        if src.is_dir():
            if dst.is_dir() and not any(dst.iterdir()):
                dst.rmdir()
            require(not dst.exists(), 'Concurrent update or unrecognized destination')
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            progress('核对已部署组件 '+name)
            if transfer:
                transfer.begin(name, index, len(groups))
            require(check_group(dst, spec, transfer) == expected[name], 'Wheel deployment differs')
    return expected


def verify_groups(cache, groups, transfer, compat6=False):
    """Read-only revalidation. Neither a journal nor a prior receipt is proof of current bytes."""
    result = {}
    backup = compat_evidence(cache.parent) if compat6 else None
    for index, (name, spec) in enumerate(groups.items(), 1):
        if transfer:
            transfer.begin(name, index, len(groups))
        folder = origins._path(_extended(cache), spec['root'])
        original = backup if name in ('py311-cu128', 'ming-kitchen') else None
        result[name] = check_group(folder, spec, transfer, original)
    return result


def main(args):
    def progress(text):
        if args.pause_file and args.pause_file.exists():
            raise Paused()
        print(text,flush=True)
    plan, groups = verify_recipe(args.plan)
    plan_hash = sha(args.plan)
    cache = origins._directory(args.cache)
    downloads = origins._directory(args.downloads)
    slot = cache.parent
    owner = read(origins._path(slot, 'state/direct-owner.json'))
    require(not (args.verify_only and args.online), 'Read-only verification cannot acquire components')
    require(not args.compat6 or args.verify_only, '07-B verification is read-only')
    require((args.verify_only and not args.receipt) or (not args.verify_only and args.receipt and
            args.receipt.absolute().parent == slot/'state/transfers'), 'Unexpected runtime receipt')
    require(cache==slot/'cache' and downloads==slot/'packages/direct' and
            owner['plan']==plan_hash and Path(owner['root'])==slot and
            owner['manifest']==sha(HERE.parent.parent/'manifest.json') and
            slot.name==owner['manifest'][:24] and slot.parent.name=='versions', 'Acquisition outside installer stage')
    require(Path(sys.executable).resolve()==cache/'h3-first-frame/runtime/venv/Scripts/python.exe'
            and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
            'Run with the verified private interpreter')
    progress('正在核对独立解释器、系统运行库、文本程序与工作流源码')
    transfer = RuntimeProgress(args.pause_file) if args.pause_file else None
    results = origins.retry_locked(lambda: origins.prepare(
        cache, downloads, online=args.online, transfer=transfer,
        verify_only=args.verify_only, repair=not args.verify_only), transfer)
    for key, info in origins.TARGETS.items():
        if key==origins.VC:
            require(results[key]['strategy']=='system-v14' and len(results[key]['system'])==10,
                    'System VC++ check failed')
        else:
            require(results[key]==plan['baseline'][key], 'Runtime source mismatch: '+key)
    if args.verify_only:
        progress('正在检查已部署的运行组件')
        results.update(origins.retry_locked(lambda: verify_groups(cache, groups, transfer, args.compat6), transfer))
    else:
        progress('正在获取锁定的 Windows Python 组件')
        results.update(origins.retry_locked(lambda: promote(
            cache, downloads, groups, plan_hash, not args.online, progress, transfer, repair=True), transfer))
    require(set(results) == set(plan['baseline']), 'Missing component group')
    if args.verify_only:
        return 0
    measured = transfer.session_net if transfer is not None else None
    save(args.receipt,dict(passed=True,plan_sha256=plan_hash,groups=results,method='direct-v1',
                           session_net=measured, http_response_bytes=measured, traffic_measured=measured is not None,
                           scope='payload bytes read by this runtime worker only, including probes and retries'))
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('cache','downloads','plan'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--receipt',type=Path)
    parser.add_argument('--verify-only',action='store_true')
    parser.add_argument('--compat6',action='store_true')
    parser.add_argument('--online',action='store_true')
    parser.add_argument('--pause-file',type=Path)
    try:
        sys.exit(main(parser.parse_args()))
    except Paused:
        print('安装已暂停，已保留下载进度。')
        sys.exit(75)
