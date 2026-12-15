"""Open the candidate workbench and collect A6 results after a native export command."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile

ROOT_ID = re.compile(r"[a-f0-9]{32}")
def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def release():
    return verify_release(read(Path(os.environ["A6_CONFIG"])))


def verify_release(cfg):
    media, app = Path(cfg["release_dir"]), Path(cfg["app"])
    require(sha(media/"manifest.json")==cfg["manifest"] and sha(media/"app.zip")==cfg["app_sha256"],
            "修订包与本次配置不一致。")
    require(read(media/"manifest.json")["version"]==cfg["version"]=="1.6-step8r", "候选版本不匹配。")
    with zipfile.ZipFile(media/"app.zip") as z:
        files={n for n in z.namelist() if not n.endswith("/")}
        for name in files:
            actual=app/name
            require(actual.resolve().is_relative_to(app.resolve()) and actual.is_file()
                    and actual.read_bytes()==z.read(name),"候选程序校验失败："+name)
        for package in ("videoengine","web","installer","tools"):
            for file in (app/package).rglob("*"):
                if file.suffix in (".py",".pyd",".js",".css",".html",".ps1"):
                    require(file.relative_to(app).as_posix() in files,"候选目录含有额外的程序文件。")
    return cfg


def project_asset(db, home, project, reference, role):
    row=db.execute("SELECT path,sha256 FROM assets WHERE project=? AND id=? AND kind=?",
                   (project,reference.get("id"),role)).fetchone()
    require(row, "找不到本次工单登记的素材。")
    base=(home/"projects"/project).resolve()
    path=(base/row["path"]).resolve(strict=True)
    require(path.is_relative_to(base) and sha(path)==row["sha256"]==reference.get("sha256"),"登记素材的摘要不一致。")
    return path


def files_for(db,home,project,item,*,segmented_jobs=None):
    frame=item["payload"]
    video=project_asset(db,home,project,frame["video"],"video")
    edit_file=project_asset(db,home,project,frame["receipt"],"receipt")
    edit=read(edit_file)
    require(sha(video)==edit["exports"]["video"]["sha256"],"成片与剪辑记录不一致。")
    shots=[]
    for work,cut in zip(frame["shots"],edit["shots"],strict=True):
        i=work["index"]
        source=project_asset(db,home,project,work["video"],"video")
        receipt=project_asset(db,home,project,work["receipt"],"receipt")
        data=read(receipt)
        require(i==cut["shot"] and sha(source)==cut["source_sha256"]==data["video"]["sha256"],
                "镜头与工单记录不一致。")
        if segmented_jobs is not None and "job" not in data["video"]:
            prompt_id=segmented_jobs(receipt.parent,data)
        else:
            job=read(receipt.parent/data["video"]["job"])
            require(job["state"]=="complete","视频工单尚未完成。")
            prompt_id=job["prompt_id"]
        shots.append({"index":i,"source_sha256":cut["source_sha256"],"job":prompt_id,
                      "model":data.get("video_backend"),"input_sha256":data.get("video_input",{}).get("sha256"),
                      "edit":{k:cut.get(k) for k in ("in_frame","out_frame_exclusive","speed","picture_treatment","sound")}})
    return video,shots


def collect_export(db,home,project,event,cfg,folder,independent,adopt,saw="unreported"):
    msgs=[]
    for row in db.execute("SELECT id,created,kind,role,text,payload FROM messages WHERE project=? AND id<=? ORDER BY id",
                          (project,event["id"])):
        msgs.append({**dict(row),"payload":json.loads(row["payload"])})
    by_job={}
    transcript=[]
    specific=[]
    for m in msgs:
        if m["role"]=="user" and m["kind"] in ("text","confirmed","control"):
            transcript.append({k:m[k] for k in ("id","created","kind","text")})
        elif m["kind"]=="video":
            job=m["payload"].get("job")
            row=db.execute("SELECT snapshot,state FROM jobs WHERE id=? AND project=?",(job,project)).fetchone()
            if not row or row["state"]!="complete":
                continue
            snap=json.loads(row["snapshot"])
            if snap.get("mode")!="rough_cut":
                continue
            parent=snap.get("source_job")
            changed=snap.get("pickup_indices") or []
            by_job[job]={"job":job,"number":len(by_job)+1,"parent":parent,"changed":changed,
                         "targeted":bool(snap.get("targeted_retake")),"instruction":snap.get("pickup_note"),
                         "payload":m["payload"],"created":m["created"]}
            if parent and len(changed)==1 and snap.get("targeted_retake"):
                specific.append(job)
    exported=json.loads(event["payload"])
    if exported.get("job") not in by_job or not specific:
        return None
    picked=by_job[exported["job"]]
    rev=picked if picked["job"] in specific else by_job[specific[-1]]
    require(rev["parent"] in by_job,"本次修改缺少首版工单。")
    first=by_job[rev["parent"]]
    first_file,old=files_for(db,home,project,first)
    revised_file,new=files_for(db,home,project,rev)
    require(len(old)==len(new)>1,"A6 需要多镜首剪与一次定向修改。")
    target=rev["changed"][0]
    diffs={j for j,(a,b) in enumerate(zip(old,new,strict=True),1) if a["source_sha256"]!=b["source_sha256"]}
    others=[a==b for j,(a,b) in enumerate(zip(old,new,strict=True),1) if j!=target]
    tracked=Path(folder)/"rows"
    tracked.mkdir(parents=True,exist_ok=True)
    tag=f'{project}-{event["id"]}'
    final=tracked/(tag+".zip")
    attested=any(v!="unreported" for v in (independent,adopt,saw))
    if final.is_file() and not attested:
        return final
    if attested:
        final=tracked/(tag+"-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".zip")
    receipts={k:v for k,v in picked["payload"].items() if k in ("video","cover","title_file")}
    picked_files={}
    for kind,filename in [("video","rough-cut.mp4"),("cover","cover.jpg"),("title_file","title.txt")]:
        ref=receipts[kind]
        require(exported.get(kind,{}).get("id")==ref["id"],"导出素材与指定版本不一致。")
        picked_files[filename]=project_asset(db,home,project,ref,kind)
    report={"recorded_at":now(),"source":"专用 A6 工作台真实 SQLite 导出事件与素材核对",
            "release":cfg["version"],"manifest":cfg["manifest"],"app_sha256":cfg["app_sha256"],"project":project,
            "first":{"number":first["number"],"job":first["job"],"shots":old,"at":first["created"]},
            "retake":{"number":rev["number"],"job":rev["job"],"changed":rev["changed"],"instruction":rev["instruction"],
                      "shots":new,"at":rev["created"]},
            "export":{"number":picked["number"],"job":picked["job"],"at":event["created"],
                      "files":{k:{"bytes":v.stat().st_size,"sha256":sha(v)} for k,v in picked_files.items()}},
            "source_changes":sorted(diffs),"unchanged_other_shots":all(others),
            "technical_checks_passed":diffs=={target} and all(others),
            "operator_report":{"independent":independent,"adopted":adopt,"saw_candidate_selfcheck":saw},
            "actions":transcript}
    if os.environ.get("A6_CONFIG"):
        a1=Path(cfg.get("evidence_root",Path(os.environ["A6_CONFIG"]).parent))/"A1"/cfg["manifest"][:24]
        if (a1/"engineering-result.json").is_file():
            check=read(a1/"engineering-result.json")
            if check["manifest"]==cfg["manifest"] and sha(a1/"selfcheck/shot.mp4")==check["video"]:
                report["installation_selfcheck"]={"manifest":cfg["manifest"],"clip_sha256":check["video"],
                    "scope":"同一修订版的工程安装与真实红球自检，现场是否看到由试用者填写。"}
    fd,tmp=tempfile.mkstemp(dir=tracked,suffix=".writing");os.close(fd);temp=Path(tmp)
    try:
        with zipfile.ZipFile(temp,"w",zipfile.ZIP_DEFLATED) as z:
            z.writestr("验收记录.json",json.dumps(report,ensure_ascii=False,indent=2))
            z.write(first_file,"首剪.mp4")
            z.write(revised_file,"重拍版.mp4")
            for k,v in picked_files.items():
                z.write(v,"指定导出/"+k)
        with zipfile.ZipFile(temp) as z:
            require(z.testzip() is None and hashlib.sha256(z.read("指定导出/rough-cut.mp4")).hexdigest()
                    ==report["export"]["files"]["rough-cut.mp4"]["sha256"],"结果包回读失败。")
        try:
            temp.rename(final)
        except FileExistsError:
            if attested or not final.is_file():
                raise
    finally:
        temp.unlink(missing_ok=True)
    return final


def collect(run,cfg,independent="unreported",adopt="unreported",saw="unreported",latest=False):
    home=run/"workspace"
    marker=run/"recovery/active.json"
    if marker.exists():
        require(Path(read(marker)["home"]).resolve()==home.resolve(),"A6 工作区位置已改变。")
    database=home/"workspace.sqlite3"
    if not database.is_file():
        return []
    results=[]
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True,timeout=4)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if marker.exists():
            ident=db.execute("SELECT id FROM workspace_identity WHERE singleton=1").fetchone()
            require(ident and ident["id"]==read(marker)["id"]==read(home/"workspace-id.json")["id"],"A6 工作区身份不一致。")
        order="ORDER BY id DESC LIMIT 1" if latest else "ORDER BY id"
        for event in db.execute("SELECT id,project,payload,created FROM messages WHERE kind='export' "+order):
            project=event["project"]
            require(ROOT_ID.fullmatch(project),"项目编号不正确。")
            target=run/"验收结果"
            completed=target/"rows"/f'{project}-{event["id"]}.zip'
            if completed.exists() and not latest:
                results.append(completed);continue
            item=collect_export(db,home,project,event,cfg,target,independent,adopt,saw)
            if item:
                results.append(item)
    if results:
        index=run/"验收结果"/"最近结果.json"
        previous=read(index) if index.is_file() else {}
        identity=results[-1].stem.split("-")[:2]
        keep_human=(not latest and previous.get("operator_record") and previous.get("export")==identity)
        if previous.get("zip")!=str(results[-1]) and not keep_human:
            description={"version":cfg["version"],"manifest":cfg["manifest"],"zip":str(results[-1]),
                         "zip_sha256":sha(results[-1]),"export":identity,
                         "operator_record":latest and any(v!="unreported" for v in (independent,adopt,saw))}
            fd,temp_name=tempfile.mkstemp(dir=index.parent,suffix=".writing");os.close(fd)
            temp=Path(temp_name)
            try:
                temp.write_text(json.dumps(description,ensure_ascii=False,indent=2),encoding="utf8")
                os.replace(temp,index)
            finally:
                temp.unlink(missing_ok=True)
    return results


def observe(run,cfg):
    error_file=run/"state/collection-errors.jsonl"
    previous=None
    while True:
        try:
            collect(run,cfg)
            previous=None
        except (OSError,ValueError,KeyError,TypeError,sqlite3.Error,zipfile.BadZipFile) as e:
            why=type(e).__name__+": "+str(e)
            if why!=previous:
                with error_file.open("a",encoding="utf8") as f:
                    print(json.dumps({"at":now(),"message":why},ensure_ascii=False),file=f)
                previous=why
        time.sleep(4)

def partial_result(run,cfg,independent,adopt,saw):
    """Return a useful receipt even when an operator reports a blocked trial."""
    database=run/"workspace/workspace.sqlite3"
    details={"version":cfg["version"],"manifest":cfg["manifest"],"collected":now(),
             "status":"incomplete","scope":"A6 当前记录，等待完整导出或核对失败原因。",
             "operator_report":{"independent":independent,"adopted":adopt,"saw_candidate_selfcheck":saw}}
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True,timeout=4)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            project=db.execute("SELECT id,status,phase,updated FROM projects ORDER BY updated DESC LIMIT 1").fetchone()
            if project:
                details["project"]={k:project[k] for k in ("id","status","updated")}
                details["jobs"]=[dict(x) for x in db.execute("SELECT id,state,created FROM jobs WHERE project=? "
                                                              "ORDER BY rowid DESC LIMIT 6",(project["id"],))]
                details["message_kinds"]=[list(x) for x in db.execute("SELECT kind,count(*) FROM messages WHERE project=? GROUP BY kind",(project["id"],))]
                failures=db.execute("SELECT error FROM jobs WHERE project=? AND state='failed' ORDER BY rowid DESC LIMIT 3",(project["id"],))
                signals=[]
                for item in failures:
                    text=item["error"] or ""
                    for name,needle in (("显存不足","out of memory|显存不足"),("图像验收","验收|拼图|多格"),
                                        ("网络连接","10054|10060|timeout|timed out"),("本地模型","CUDA|本地模型")):
                        if re.search(needle,text,re.I) and name not in signals:
                            signals.append(name)
                details["failure_signals"]=signals
    target=run/"验收结果"/"rows"
    target.mkdir(parents=True,exist_ok=True)
    final=target/("A6-未完成-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".zip")
    with zipfile.ZipFile(final,"x",zipfile.ZIP_DEFLATED) as z:
        z.writestr("当前情况.json",json.dumps(details,ensure_ascii=False,indent=2))
    with zipfile.ZipFile(final) as z:
        require(z.testzip() is None,"当前情况包回读失败。")
    return final


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--verify",action="store_true");group.add_argument("--serve",type=int)
    group.add_argument("--latest",action="store_true")
    parser.add_argument("--independent",choices=["unreported","yes","no"],default="unreported")
    parser.add_argument("--adopt",choices=["undecided","unreported","yes","no"],default="unreported")
    parser.add_argument("--saw-selfcheck",choices=["unreported","yes","no"],default="unreported")
    args=parser.parse_args()
    cfg=release()
    run=Path(os.environ["A6_RUN"]).resolve(strict=True)
    if args.verify:
        print("候选版应用文件已核验。");return
    if args.latest:
        files=collect(run,cfg,args.independent,args.adopt,args.saw_selfcheck,latest=True)
        if not files:
            partial=partial_result(run,cfg,args.independent,args.adopt,args.saw_selfcheck)
            print("当前情况已保存。可以在同一项目继续完成多镜首剪、只改一镜和指定导出。\n"+str(partial))
        else:
            print("本次验收包已保存。\n"+str(files[-1]))
        return
    sys.path.insert(0,cfg["app"])
    from videoengine import app
    require(Path(app.__file__).resolve()==Path(cfg["app"])/"videoengine/app.py","工作台程序来源不匹配。")
    threading.Thread(target=observe,args=(run,cfg),daemon=True).start()
    sys.argv=[str(app.__file__),"--port",str(args.serve),"--data",str(run/"workspace"),"--recovery-dir",str(run/"recovery")]
    app.main()


if __name__=="__main__":
    main()
