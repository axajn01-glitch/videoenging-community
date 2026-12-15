"""Build a preview from pinned A1 or direct.5 media and a clean source commit, offline."""
import argparse
from pathlib import Path
import json
import subprocess
import sys
import zipfile
import io
import hashlib

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'installer'))
import build_release as base
sys.path.insert(0,str(ROOT/'tools'))
from verify_delivery import (DIRECT5_SHA, DIRECT_FILES, LOCAL, MAX_ARCHIVE, NEW_APPLICATION, NOTICES,
                             PINS, REVIEWED_EDITS,
                             REVISION, SETUP_SHA, TEXT, VERSION, guide, read_small, review_source, verify, verify_assets)

PREFIX='VIDEOENGINE-Windows-x64/'
APP='efed25940b1358e1615c8a374155035676cc1d57a9aa8061656d4232af4b4cbb'
INVENTORY='installer/runtime-inventory.json'
INVENTORY_SHA='473aff5e8150c6337112cfb59ac6a31132cd06baa2eebe84d3818afb47c4d20e'
STEM=f'videoenging-{VERSION}-{REVISION}-windows-x64'
DIRECT=DIRECT_FILES
EXTRA={'installer/licenses/DELIVERY/'+name for name in ('README.md','COMPONENTS.csv','SHA256.txt')}
BOOT=base.LICENSE_FILES | set(base.BOOT_FILES) | DIRECT | EXTRA | {'installer/build_runtime.lock.json',INVENTORY}
TESTS={'installer/tests/'+f for f in ('test_direct_runtime.py','test_wheel_source.py','check_wheel_records.py','test_origins.py')}
ADDED=TESTS | NEW_APPLICATION | {'tests/step7_direct.ps1','installer/build_direct.py','tools/verify_delivery.py',
               'videoengine/publishing.py','web/favicon.svg'}
EDITABLE={'README.md','工作步骤.md','installer/INSTALL.md','installer/THIRD_PARTY.md','installer/BUILD.md','installer/setup-core.ps1','installer/preflight.ps1',
          'installer/setup-ui.ps1','tools/uninstall/Uninstall-VIDEOENGINE.ps1','installer/open.ps1','installer/channels.ps1',
          'web/app.js','web/index.html','web/styles.css','videoengine/app.py','videoengine/media.py','videoengine/h3.py',
          'videoengine/frames.py','videoengine/planner.py','tests/step7_preflight.ps1'}
MAINTENANCE=REVIEWED_EDITS


def git(*a):
    return subprocess.check_output(['git','-C',str(ROOT),*a])


def check(ok,what):
    if not ok:
        raise ValueError(what)


def unpack(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return {n:archive.read(n) for n in archive.namelist()}


def archive(files, prefix='', comment=b''):
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w') as z:
        z.comment=comment
        for name,data in sorted(files.items()):
            key=zipfile.ZipInfo(prefix+name,(2026,12,14,0,0,0))
            key.compress_type=zipfile.ZIP_STORED if name=='app.zip' else zipfile.ZIP_DEFLATED
            key.create_system=3
            key.external_attr=0o100644<<16
            z.writestr(key,data)
    raw=buffer.getvalue()
    check(unpack(raw)=={prefix+k:v for k,v in files.items()},'ZIP readback')
    return raw


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(obj):
    return (json.dumps(obj,indent=2,sort_keys=True,ensure_ascii=False)+'\n').encode('utf8')


def list_source(commit):
    listing={}
    for entry in git('ls-tree','-r','-z',commit).split(b'\0'):
        if entry:
            info,name=entry.split(b'\t',1)
            listing[name.decode()]=info.decode().split()
    return listing


def source_file(name,listing):
    p=ROOT/name
    check(p.resolve(strict=True)==p and p.is_relative_to(ROOT),'Unexpected path: '+name)
    check(p.stat().st_size <= MAX_ARCHIVE, 'Oversized source: '+name)
    data=p.read_bytes()
    oid=hashlib.sha1(('blob '+str(len(data))+'\0').encode()+data).hexdigest()
    mode='100644'
    check(listing.get(name)==[mode,'blob',oid], 'Untracked or different file: '+name)
    base.check_pin(name,data)
    return data


def source_archive(commit):
    files={}
    listing=list_source(commit)
    check(len({n.casefold() for n in listing})==len(listing),'Source path collision')
    total=0
    for name in listing:
        path=Path(name)
        check(path.suffix in TEXT|{'.cjs','.yml','.yaml'} or name in PINS
              or path.name in {'.gitattributes','.gitignore','LICENSE','NOTICE'},'Review source file: '+name)
        body=source_file(name,listing)
        total+=len(body)
        check(total<=MAX_ARCHIVE,'Review source archive size')
        if name in PINS:
            check(sha(body)==PINS[name],'Changed source pin: '+name)
        else:
            body.decode('utf-8-sig')
            check(b'\0' not in body and not LOCAL.search(body),'Private or binary source: '+name)
        files[name]=body
    review_source(files)
    return archive(files,'videoenging/',commit.encode())


def previous_media(media,notices,from_direct):
    if from_direct:
        check(media.stat().st_size==4168690,'Unexpected direct.5 size')
        raw=read_small(media)
        check(sha(raw)==DIRECT5_SHA,'Use the pinned direct.5 Windows ZIP')
        verify(raw,read_small(notices))
        files=unpack(raw)
        return unpack(files[PREFIX+'app.zip']),files[PREFIX+'Setup.exe'],MAINTENANCE
    original=read_small(media/'app.zip')
    exe=read_small(media/'Setup.exe')
    check(sha(original)==APP and sha(exe)==SETUP_SHA,'Use the verified A1 application and launcher')
    return unpack(original),exe,EDITABLE


def build(media,notices,commit,*,from_direct=False):
    check(git('rev-parse','HEAD').strip().decode()==commit and not git('status','--porcelain','--untracked-files=all'),
          'Select a clean committed source')
    prior,exe,allowed=previous_media(media,notices,from_direct)
    check(sha(prior[INVENTORY])==INVENTORY_SHA,'Inventory changed')
    names=BOOT|ADDED|set(prior)
    app={INVENTORY:prior[INVENTORY]}
    listing=list_source(commit)
    check(not {n for n in listing if n.startswith(('web/','videoengine/')) and n not in names},
          'Unreviewed application file missing from the release list')
    for name in sorted(names-{INVENTORY}):
        data=source_file(name,listing)
        check(name not in prior or name in allowed or prior[name]==data,'Unexpected production change: '+name)
        app[name]=data
    lock=json.loads(app['installer/build_runtime.lock.json'])
    check(lock['groups']==json.loads(app[INVENTORY])['groups'],'Runtime inventory does not match group pins')
    plan={'format':'direct-v1','baseline':lock['groups'],'download_estimate_bytes':12*1024**3,
          'staging_reserve_bytes':4*1024**3,'files':{name:sha(app[name]) for name in DIRECT},
          'route':'user-local or user-approved upstream acquisition only',
          'system_vc':'Microsoft-signed x64 v14 >= 14.44.35211.0; no app-local VC143 bundle',
          'wheel_groups':json.loads(app['installer/direct/wheels.lock.json'])['groups']}
    outer={k:app[k] for k in BOOT}
    outer.update({'Setup.exe':exe,'app.zip':archive(app),'runtime-plan.json':encoded(plan)})
    packs=[dict(file=name,role=role,format=fmt,bytes=len(outer[name]),expanded_bytes=size,sha256=sha(outer[name]))
           for role,name,fmt,size in [('app','app.zip','zip',sum(map(len,app.values()))),
                                     ('runtime','runtime-plan.json','direct-v1',lock['archive']['expanded_bytes'])]]
    spec=dict(schema=1,version=VERSION,delivery_revision=REVISION,channel='preview',
              packages=packs,source_commit=commit,notices_sha256=sha(read_small(notices)))
    outer['manifest.json']=encoded(spec)
    raw=archive(outer,PREFIX)
    result=verify(raw,read_small(notices))
    result.update(manifest_sha256=sha(outer['manifest.json']),bytes=len(raw),packages=packs)
    return raw,result


def release_assets(blob,proof,notices):
    commit=proof['source_commit']
    data={STEM+'.zip':blob,STEM.removesuffix('windows-x64')+'source.zip':source_archive(commit),
          'DIRECT-INSTALL.md':guide(proof),NOTICES:read_small(notices)}
    check(sha(data[NOTICES])==proof['notices_sha256'],'Notices changed during build')
    data['SHA256-DIRECT.txt']=''.join(f'{sha(data[k])}  {k}\n' for k in sorted(data)).encode()
    return data


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    inputs=parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--a1',type=Path)
    inputs.add_argument('--from-direct',type=Path,help='Pinned direct.5 Windows ZIP')
    parser.add_argument('--assets',action='store_true',help='Emit and verify the five review assets')
    parser.add_argument('--notices',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--source-commit',required=True)
    a=parser.parse_args()
    blob,result=build(a.a1 or a.from_direct,a.notices,a.source_commit,from_direct=bool(a.from_direct))
    if a.assets:
        check(not a.output.exists() or not any(a.output.iterdir()),'Choose an empty output directory')
    outputs=release_assets(blob,result,a.notices) if a.assets else {STEM+'.zip':blob}
    a.output.mkdir(parents=True,exist_ok=True)
    for name,content in outputs.items():
        with (a.output/name).open('xb') as out:
            out.write(content)
    if a.assets:
        result.update(verify_assets(a.output, source_commit=a.source_commit))
    print(encoded(result).decode())
