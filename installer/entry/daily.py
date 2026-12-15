"""Opt-in per-user daily entry. No installer, model copying, data migration or automatic promotion."""
from __future__ import annotations
import argparse, hashlib, http.client, json, os, queue, re, sqlite3, sys, threading, time, zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from entry_txn import Guard, EntryError, run_bounded, _stopped

BASE = '0bfed3900e6f9e0aaaf4f66872f0ebbbacb8243975cd8773814e135bfcb5c960'
RUNTIME = '4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86'
APP = 'efed25940b1358e1615c8a374155035676cc1d57a9aa8061656d4232af4b4cbb'
SOURCE = '4aba29331cd0809077331bef8eaf4dc3b15dbcbc'
PY = '28d2965d061656abbe3a46100bd3342d1152185289445d489782a21a8cfe9b57'
EXE = '3f566baedd6251fe9289a2e356c97dd2da53e3937beff9b31b4aeeda10400aa0'
VERSION = '1.6.5-rc.1+a1.1'
PS = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'


def require(ok, reason):
    if not ok:
        raise EntryError(reason)


def digest(p):
    with p.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()


def read(p):
    require(p.stat().st_size < 4*1024**2, '记录过大')
    return json.loads(p.read_text(encoding='utf-8-sig'))


def save(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open('xb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def identity():
    manifest = dict(version=VERSION, channel='stable', mode='local-entry-only',
                    app_sha256=APP, application_commit=SOURCE, launcher=EXE,
                    shared_manifest=BASE, shared_runtime=RUNTIME,
                    scripts={x:digest(HERE.parent/x) for x in ('channels.ps1','open.ps1')})
    return manifest, hashlib.sha256(encode(manifest)).hexdigest()


def inspect_store(home, wid):
    dbfile = home/'workspace.sqlite3'
    for ext in ('-wal', '-journal'):
        side = Path(str(dbfile)+ext)
        require(not side.exists() or not side.stat().st_size, '原库仍有待合并记录，请关闭原程序再继续')
    require(dbfile.stat().st_size <= 128*1024**2, '超出轻量备份范围，未改动原件')
    with closing(sqlite3.connect(dbfile.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        require(db.execute('pragma quick_check').fetchall()==[('ok',)], '工作区数据库检查异常')
        require(db.execute('select id,schema_version from workspace_identity where singleton=1').fetchone()==(wid,1),
                '工作区身份或版本不符')
        require(not db.execute("select 1 from jobs where state='active' limit 1").fetchone() and
                not db.execute("select 1 from projects where status in ('queued','discussing','planning','rendering') limit 1").fetchone(),
                '有任务尚未结束')
        tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        counts = {}
        for name in ('projects','profiles','assets','messages','jobs','memory_choices','memory_settings','memory_offers'):
            if name in tables:
                counts[name] = db.execute('select count(*) from '+name).fetchone()[0]
        ids = sorted(r[0] for r in db.execute("select id from projects where owner='default'"))
        for project, name, value in db.execute('select project,path,sha256 from assets'):
            path = home/'projects'/project/name
            require(path.resolve().is_relative_to((home/'projects').resolve()) and digest(path)==value,
                    '原有素材位置或摘要不一致')
    return counts, ids


def check_old(old, slot, media, backup, wid, report):
    home = old/'workspace'
    receipt = read(slot/'install-receipt.json')
    require(receipt['version']=='1.6-step7' and digest(old/'VIDEOENGINE.exe')==
            '663bc2680c75424424ecc78f4a9eb54a88960085b3b8ba784bf0f9fac2933ce3' and
            digest(old/'installer/open.ps1')=='eaf669d55fb7d8faf67f73140e87fe6f3c33fa24028bc937f556209fe2a9eeed',
            '原启动器或版本不同')
    proof = read(slot/'selfcheck/verified.json')
    require(proof.get('state')=='passed' and proof['video_sha256']==digest(slot/'selfcheck/shot.mp4')
            and proof['stream']['decoded_frames']==39, '原自检回执与原片不符')
    require((slot/'state'/(RUNTIME+'.ok')).read_text('utf-8-sig').strip()==RUNTIME, '运行组件指纹不同')
    cache = slot/'cache'
    require(cache.resolve()==cache and digest(cache/'h3-first-frame/runtime/venv/Scripts/python.exe')==PY,
            '解释器或缓存路径变化')
    require(digest(media/'app.zip')==APP and digest(media/'Setup.exe')==EXE, '应用压缩包或启动器不匹配')
    require(digest(HERE/'step7.json')=='4b03b34e6c07059921446393a1f6bb092b18f9c25f60bfb44d638e4f40e73e7c', '原始索引不同')
    original = read(HERE/'step7.json')
    for key, value in original.items():
        require(digest(slot/'app'/key)==value, '原应用内容变化，请先核对补丁')
    with zipfile.ZipFile(media/'app.zip') as z:
        for name in ('models.json','build_runtime.lock.json','runtime-inventory.json','ffmpeg-upstream.json',
                     'licenses/MiniMax-H3.txt','licenses/MiniMax-H3-Image.txt'):
            require(hashlib.sha256(z.read('installer/'+name)).hexdigest()==original['installer/'+name],
                    '模型、依赖或许可条款有变化')
    consent=receipt['license_acceptance']
    require(consent.get('accepted') is True and consent['h3']==original['installer/licenses/MiniMax-H3.txt'] and
            consent['h3_image']==original['installer/licenses/MiniMax-H3-Image.txt'], '原授权回执不符')
    for spec in read(slot/'app/installer/ffmpeg-upstream.json')['installed_files']:
        require(digest(cache/spec['path'])==spec['sha256'], '导出组件不符')
    counts, ids = inspect_store(home, wid)
    report['counts'] = counts
    report['original_files'] = len(original)
    report['selfcheck_inherited_frames'] = 39
    # Exact on-disk copies for emergency recovery only. Never auto-restore a database over new work.
    for name in ('workspace/workspace.sqlite3','workspace/workspace-id.json','recovery/active.json','active.json'):
        p = old/name
        saved = backup/'snapshots'/digest(p)/name
        if not saved.exists():
            save(saved, p.read_bytes())
        require(digest(saved)==digest(p), '备份与当前工作区不一致')
    models = read(slot/'app/installer/models.json')['files']
    require(len(models)==13 and sum(i['bytes'] for i in models)==70776463775, '模型锁不符')
    for i, spec in enumerate(models,1):
        print(f'只读核验已安装权重 {i}/{len(models)}',flush=True)
        p = cache/spec['path']
        require(p.resolve()==p and p.stat().st_size==spec['bytes'] and digest(p)==spec['sha256'], '模型内容不同，未下载或修补')
    report['model_sha256_verified']=len(models)
    return ids


def stage(old, new, media, info, sha, original):
    rel = 'versions/'+sha[:24]
    parent = old/original['slot']
    active = dict(slot=rel,version=VERSION,channel='stable',manifest=sha,cache=str(parent/'cache'),
                  gpu_uuid=original['gpu_uuid'],profile=original['profile'] or 'standard-cu130',
                  workspace=str(old/'workspace'),recovery=str(old/'recovery'))
    record = dict(active, root=str(new/rel), shared_manifest=BASE, shared_runtime=RUNTIME,
                  selfcheck=str(parent/'selfcheck/verified.json'), selfcheck_origin='inherited',
                  application_commit=SOURCE, license_acceptance=read(parent/'install-receipt.json')['license_acceptance'])
    files={'active.json':encode(active), rel+'/install-receipt.json':encode(record),
           rel+'/local-manifest.json':encode(info), 'VIDEOENGINE.exe':(media/'Setup.exe').read_bytes()}
    for item in info['scripts']:
        files['installer/'+item]=(HERE.parent/item).read_bytes()
    with zipfile.ZipFile(media/'app.zip') as z:
        require(len(z.namelist())==len(set(z.namelist()))==121, '应用成员数量不符')
        for item in z.namelist():
            files[rel+'/app/'+item]=z.read(item)
    if not new.exists():
        with TemporaryDirectory(prefix='ve-stage-',dir=old.parent) as tmp:
            root = Path(tmp)/'daily'
            for name, data in files.items():
                require((root/name).resolve().is_relative_to(root), '应用位置异常')
                save(root/name,data)
            root.rename(new)
    require(new.resolve()==new,'应用位置被重定向')
    for name, data in files.items():
        p=new/name
        require(p.resolve()==p and p.read_bytes()==data,'应用文件未通过校验 '+Path(name).name)
    app=new/rel/'app'
    require({p.relative_to(new).as_posix() for p in app.rglob('*') if p.is_file()}==
            {k for k in files if k.startswith(rel+'/app/')},'应用目录有额外文件')
    return active


def check_binding(new, active):
    # Load the actual PowerShell 5.1 launcher's resolution functions, without starting a service.
    script = r"""
    $ErrorActionPreference='Stop'
    $r=$env:VE_ENTRY_TRIAL
    . (Join-Path $r 'installer/channels.ps1')
    $x=Read-VEActivation $r 'stable'
    Assert-VEChannelBinding $x
    $slot=Get-VERuntimeSlot $x (Join-Path $r $x.slot)
    if((Join-Path $slot 'cache') -ne $env:VE_EXPECTED_CACHE){throw 'cache'}
    if((Get-VEWorkspaceIdentity $x).id -ne $env:VE_EXPECTED_ID){throw 'workspace'}
    $errs=$null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $r 'installer/open.ps1'), [ref]$null,[ref]$errs)
    if($errs){throw 'launcher'}
    """
    env=dict(os.environ,VE_ENTRY_TRIAL=str(new),VE_EXPECTED_CACHE=active['cache'],
             VE_EXPECTED_ID=read(Path(active['workspace'])/'workspace-id.json')['id'])
    p=run_bounded([str(PS),'-NoProfile','-NoLogo','-NonInteractive','-STA','-ExecutionPolicy','Bypass','-Command',script],env=env,capture=True,timeout=30,label='核对启动路径')
    if p.returncode:
        print(p.stderr.decode('utf8','replace')[:600])
        raise EntryError('未通过实际启动路径校验，保留原入口')


def _request(port, route):
    require(0<port<65536,'端口无效')
    with closing(http.client.HTTPConnection('127.0.0.1',port,timeout=8)) as h:
        h.request('GET', route)
        res=h.getresponse()
        require(res.status==200,'工作台返回异常 '+str(res.status))
        data=res.read(4*1024**2+1)
        require(len(data)<=4*1024**2,'工作台响应过大')
        return json.loads(data)


def get(port, route, timeout=10):
    # An inactivity timeout alone does not bound a slowly streaming response.
    result=queue.Queue(1)
    def query():
        try:
            result.put((True,_request(port,route)))
        except Exception as exc:
            result.put((False,exc))
    threading.Thread(target=query,daemon=True).start()
    try:
        ok,value=result.get(timeout=timeout)
    except queue.Empty:
        raise EntryError('本机工作台响应超时 '+route) from None
    if not ok:
        raise value
    return value


def confirm(new, active, ids, wid, report, *, already_running=False, checkpoint=None):
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('VIDEOENGINE_', 'PYTHON', 'CONDA'))}
    env['VIDEOENGINE_NO_BROWSER']='1'
    running=Path(env['LOCALAPPDATA'])/'VIDEOENGINE/releases/running-stable.json'
    for retry in (False,True):
        if checkpoint:
            checkpoint('reuse' if retry else 'launch')
        if retry or not already_running:
            label='核对重复启动' if retry else '首次启动'
            timeout=35 if retry else 150
            print(f'{label}，上限 {timeout} 秒。',flush=True)
            start=time.monotonic()
            p=run_bounded([str(new/'VIDEOENGINE.exe')],cwd=new,env=env,timeout=timeout,label=label)
            report['reuse_seconds' if retry else 'launch_seconds']=round(time.monotonic()-start,3)
            require(p.returncode==0,label+'失败，保留启动日志')
        r=read(running)
        require(r==read(new/'server.json') and r['manifest']==active['manifest'] and Path(r['root'])==new
                and r['channel']=='stable' and r['version']==VERSION and not _stopped(r), '启动进程记录不一致')
        print('核对本机服务、版本与原工作区。',flush=True)
        if checkpoint:
            checkpoint('reuse_http' if retry else 'launch_http')
        status=get(r['port'],'/api/release')
        require(status['managed'] and status['current'] and not status['retired'] and status['workspace_id']==wid
                and Path(status['workspace'])==Path(active['workspace']) and status['running']['manifest']==active['manifest']
                and status['running']['channel']=='stable' and status['running']['version']==VERSION,'工作区或服务不符')
        identity=(r['process'],r['started'],r['port'])
        if not retry:
            first=identity
            require(sorted(x['id'] for x in get(r['port'],'/api/projects'))==ids,'项目列表不同')
            report['projects_matched']=len(ids)
            report['managed_stable_http']=True
            report['service']=dict(pid=first[0],started=first[1],port=first[2])
        else:
            require(identity==first,'服务未复用')
            report['service_reused']=True


def run(opts, report, checkpoint=None):
    old=opts.root.absolute()
    require(old.resolve()==old and old.parent!=old,'原目录无效')
    info, sha = identity()
    new=old.parent/('videoenging-'+sha[:16])
    backup=old.parent/('entry-backup-'+sha[:16])
    report.update(manifest=sha,version=VERSION,application_commit=SOURCE,old_manifest=BASE)
    require(backup.resolve()==backup,'备份位置变化')
    def guard():
        return Guard(old, new, backup, BASE, sha)
    print('正在锁定原工作区、核对原快捷方式及当前用户版本。',flush=True)
    with guard() as g:
        state=g.inspect()
        if opts.action=='rollback':
            report['entry']=g.rollback()
            report['restored']=True
            return
        if state=='partial':
            report['entry']=g.rollback()
            raise EntryError('已恢复上次中断的原入口，可重新执行接管')
        if state=='new':
            report['entry']=g.verify()
            raise EntryError('当前已经是新入口，未重复接管。请从开始菜单打开工作台')
        wid=g.identity
        snapshot=digest(old/'workspace/workspace.sqlite3')
        if checkpoint:
            checkpoint('verify_source')
        ids=check_old(old, old/g.original['slot'], opts.media, backup, wid, report)
        if checkpoint:
            checkpoint('prepare_entry')
        active=stage(old, new, opts.media, info, sha, g.original)
        check_binding(new,active)
        require(snapshot==digest(old/'workspace/workspace.sqlite3'), '原工作区内容有变化')
        print('复用原运行环境，保留原数据和旧程序。正在切换开始菜单。',flush=True)
        report['entry']=g.activate()
        require(read(g.stable)['cache']==active['cache'],'缺少共享缓存登记')
    try:
        print('正在验证正式启动器与重复启动服务复用。',flush=True)
        confirm(new, active, ids, wid, report, checkpoint=checkpoint)
    except BaseException:
        try:
            with guard() as g:
                report['entry']=g.rollback()
                report['restored']=True
        except Exception:
            report['restored']=False
            print('服务或入口仍受保护，未强制回退。请先核对服务状态和本次回执。')
        raise


def checkpoint_writer(target, report):
    """Keep the last complete stage even if verification is interrupted."""
    def write(stage):
        report.update(stage=stage,updated=datetime.now().astimezone().isoformat(timespec='seconds'))
        if stage=='begin':
            save(target,encode(report))
        else:
            temporary=target.with_suffix('.tmp')
            save(temporary,encode(report))
            temporary.replace(target)
    return write


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['activate','rollback'])
    for i in ('root','media','reports'):
        p.add_argument('--'+i,required=True,type=Path)
    opts=p.parse_args()
    report=dict(action=opts.action,passed=False,time=datetime.now().astimezone().isoformat(timespec='seconds'))
    target=opts.reports/('daily-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.json')
    checkpoint=checkpoint_writer(target,report)
    checkpoint('begin')
    try:
        run(opts,report,checkpoint)
        report['passed']=True
    except (Exception,KeyboardInterrupt) as exc:
        report['failed_stage']=report['stage']
        report['error']=str(exc) if isinstance(exc,EntryError) else type(exc).__name__
        if isinstance(exc,OSError):
            report['winerror']=getattr(exc,'winerror',None)
            if exc.filename: report['file']=Path(exc.filename).name
        print('未完成本次操作。',str(exc))
    finally:
        checkpoint('complete' if report['passed'] else 'failed')
        print('接管工具回执',target.name)
    if report['passed']:
        print('已回到原入口。' if opts.action=='rollback' else '已确认当前用户的唯一日常入口。请从开始菜单打开 VIDEOENGINE。')
    return 0 if report['passed'] else 1

if __name__=='__main__':
    sys.exit(main())
