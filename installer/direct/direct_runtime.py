"""Install the approved upstream projection into an inactive, installer-owned slot only."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import origins
import wheel_source as wheels


class Paused(Exception):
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


def check_group(folder, spec):
    hashes = {}
    dirs = [folder]
    while dirs:
        directory = dirs.pop()
        origins._directory(directory)
        for path in directory.iterdir():
            require(origins._regular(path), 'Missing file')
            if path.is_dir():
                dirs.append(path)
            else:
                hashes[path.relative_to(folder).as_posix()] = (bytes.fromhex(sha(path)), path.stat().st_size)
    return wheels._verify(hashes, spec)


def promote(cache, downloads, groups, plan_hash, offline, progress):
    # Stage on the same volume. Promote via directory rename only. A crash after a
    # rename is resumed by checking the source or destination of each group.
    # Use extended paths after owner and root checks. Never pass these names
    # to extension loaders, subprocess launchers or the workspace registry.
    if os.name=='nt' and len(cache.drive)==2 and cache.drive.endswith(':'):
        cache = Path('\\\\?\\' + str(cache))
        downloads = Path('\\\\?\\' + str(downloads))
    state = cache.parent/'state/wheels-ready.json'
    area = cache.parent/'state'
    expected = {name:{key:g[key] for key in ('files','bytes','sha256')} for name,g in groups.items()}
    staged_plan=area/'wheels-complete/plan.json'
    if not state.exists() and origins._regular(staged_plan.parent) and origins._regular(staged_plan):
        require(read(staged_plan)=={'sha256':plan_hash,'groups':expected}, 'Unrecognized interrupted stage')
        save(state, read(staged_plan))
    resumed = origins._regular(state)
    if not resumed:
        for g in groups.values():
            root = origins._path(cache,g['root'])
            require(not root.exists() or (root.is_dir() and not any(root.iterdir())),
                    'Unrecognized wheel destination')
        # A normal pause or failed download leaves verified source archives and no partial target.
        tmp = tempfile.TemporaryDirectory(prefix='ve-', dir=area)
        try:
            staged = Path(tmp.name)
            actual = wheels.install_wheels(staged, downloads, offline=offline, report=progress)
            require(actual == expected, 'Unqualified staged wheels')
            target = area/'wheels-complete'
            require(not target.exists(), 'Found uncommitted staging directory, preserving files')
            save(staged/'plan.json', {'sha256':plan_hash,'groups':expected})
            staged.rename(target)
        finally:
            tmp.cleanup()
        save(state, {'sha256': plan_hash, 'groups': expected})
    require(read(state)=={'sha256':plan_hash,'groups':expected}, 'Wheel installation journal mismatch')
    source = origins._directory(area/'wheels-complete')
    require(origins._regular(staged_plan) and read(staged_plan)==read(state), 'Staging plan mismatch')
    # A journal authenticates the expected hashes, not the bytes left on disk.
    # On restart, check all pending groups before moving any of them into cache.
    if resumed:
        for name, spec in groups.items():
            src = origins._path(source, spec['root'])
            dst = origins._path(cache, spec['root'])
            require(src.is_dir() or dst.is_dir(), 'Missing staged package group')
            if src.is_dir():
                require(not dst.exists() or (dst.is_dir() and not any(dst.iterdir())),
                        'Concurrent update or unrecognized destination')
                progress('核对中断后暂存组件 '+name)
                require(check_group(src, spec) == expected[name], 'Staged wheel group differs')
    for name, spec in groups.items():
        src = origins._path(source,spec['root'])
        dst = origins._path(cache,spec['root'])
        require(src.is_dir() or dst.is_dir(), 'Missing staged package group')
        if src.is_dir():
            if dst.is_dir() and not any(dst.iterdir()):
                dst.rmdir()
            require(not dst.exists(), 'Concurrent update or unrecognized destination')
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
        progress('核对已部署组件 '+name)
        require(check_group(dst,spec) == expected[name], 'Wheel deployment differs')
    return expected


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
    owner = read(slot/'state/direct-owner.json')
    require(cache==slot/'cache' and downloads==slot/'packages/direct' and
            owner['plan']==plan_hash and Path(owner['root'])==slot and
            owner['manifest']==sha(HERE.parent.parent/'manifest.json') and
            slot.name==owner['manifest'][:24] and slot.parent.name=='versions' and
            args.receipt.absolute().parent==slot/'state/transfers', 'Acquisition outside installer stage')
    require(Path(sys.executable).resolve()==cache/'h3-first-frame/runtime/venv/Scripts/python.exe'
            and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
            'Run with the verified private interpreter')
    progress('正在核对独立解释器、系统运行库、文本程序与工作流源码')
    results = origins.prepare(cache, downloads, online=args.online)
    for key, info in origins.TARGETS.items():
        if key==origins.VC:
            require(results[key]['strategy']=='system-v14' and len(results[key]['system'])==10,
                    'System VC++ check failed')
        else:
            require(results[key]==plan['baseline'][key], 'Runtime source mismatch: '+key)
    progress('正在获取锁定的 Windows Python 组件')
    results.update(promote(cache, downloads, groups, plan_hash, not args.online, progress))
    require(set(results) == set(plan['baseline']), 'Missing component group')
    save(args.receipt,dict(passed=True,plan_sha256=plan_hash,groups=results,method='direct-v1',
                           http_response_bytes=None, traffic_measured=False))
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('cache','downloads','plan','receipt'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--online',action='store_true')
    parser.add_argument('--pause-file',type=Path)
    try:
        sys.exit(main(parser.parse_args()))
    except Paused:
        print('安装已暂停，已保留下载进度。')
        sys.exit(75)
