"""Version-bound, text-only draft revisions. Project messages are the revision log."""
import asyncio
import json
import math
import re
import uuid

from aiohttp import web

from . import memory, ve_assist

KEYS = {"人物", "时间", "场景", "服装", "动作", "运镜"}
ID = re.compile(r"^[a-zA-Z0-9_:.-]{1,96}$")


def require(ok, reason="分镜草稿格式无效。"):
    if not ok:
        raise web.HTTPBadRequest(text=reason)


def token(ws, p, db):
    # A cut review is independent of the text draft. Only bind story revisions
    # used for impact hints, not a separate person's review cursor or verdict.
    revision = None
    if ve_assist.exists(db, "ve_direction") and (p["status"] == "awaiting" or p["active_version_job"]):
        board = ve_assist.digest(ve_assist.source(p)[0])
        saved = db.execute("SELECT rev FROM ve_direction WHERE project=? AND board=?", (p["id"], board)).fetchone()
        revision = saved[0] if saved else None
    return ve_assist.digest([ws.wid, ws._director_epoch, ws.terms.version, p["owner"], p["id"],
                             p["status"], p["updated"], p["active_version_job"], p["shots"],
                             p["messages"][-1]["id"] if p["messages"] else None, revision,
                             p["preferences"]])


def positive(t):
    return type(t) in (int, float) and 0.1 <= t <= 600 and math.isfinite(t)


def validate(shots, valid_ids, check):
    require(isinstance(shots, list) and 1 <= len(shots) <= 12, "每份草稿应保留 1 至 12 镜。")
    seen = set()
    for s in shots:
        require(isinstance(s, dict) and set(s) <= {"id","text","origin","locks","parents","duration"})
        identity, text, locks = s.get("id"), s.get("text"), s.get("locks")
        require(isinstance(identity, str) and ID.fullmatch(identity) and identity not in seen)
        seen.add(identity)
        require(isinstance(text, str) and text.strip() and len(text) <= 800 and "\0" not in text,
                "每镜需要 1 至 800 字。")
        check(text)
        require(positive(s.get("duration")) and isinstance(locks, list) and len(locks) <= len(KEYS)
                and all(isinstance(k,str) and k in KEYS for k in locks) and len(locks)==len(set(locks)))
        origin = s.get("origin")
        require((origin is None or type(origin) is int) and origin == valid_ids.get(identity),
                "镜头来源不匹配，请重新打开草稿。")
        parents = s.get("parents", [])
        require(isinstance(parents, list) and len(parents) <= 12
                and all(isinstance(k,str) and ID.fullmatch(k) for k in parents))
    return shots


def view(db, p):
    """Recover earlier drafts only on the current branch; never attach a different cut."""
    require(p["status"] in ("awaiting", "completed"), "请先完成当前操作，再打开分镜草稿。")
    msgs = p["messages"]
    job = p.get("active_version_job") if p["status"] == "completed" else None
    last = next((m for m in reversed(msgs) if m["kind"] == "proposal"), None)
    meta = (last or {}).get("payload", {}).get("studio") if not job else None
    key = meta["key"] if meta else ("film:" + job if job else "draft:" + str(last and last["id"]))
    history, images, story = [], {}, {}
    if meta:
        entries = [m["payload"]["studio"] for m in msgs if m["kind"] == "proposal"
                   and m["payload"].get("studio", {}).get("key") == key]
        first = entries[0]
        history = [first["base"]] + [entry["entry"] for entry in entries]
        images.update(entries[-1].get("images", {}))
        story.update(entries[-1].get("story", {}))
    else:
        texts = p["shots"]
        cuts = []
        if job:
            film = next((m["payload"] for m in msgs if m["kind"] == "video"
                         and m["payload"].get("job") == job), {})
            row = db.execute("SELECT snapshot,plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                             (p["id"],job)).fetchone()
            require(row is not None, "缺少采用版分镜。")
            saved = json.loads(row["snapshot"])
            actions = (json.loads(row["plan"] or "{}") or {}).get("shots") or []
            texts = list(saved.get("shots") or [])
            cuts = film.get("cuts") or []
            for i,s in enumerate(film.get("shots") or []):
                require(s.get("index") == i+1 and s.get("job",job)==job)
                if i < len(texts) and i < len(actions):
                    texts[i] = actions[i].get("action") or texts[i]
                url = (s.get("first_frame") or {}).get("url")
                if url:
                    images[str(i+1)] = url
        require(isinstance(texts,list) and 1 <= len(texts) <= 12
                and all(isinstance(t,str) and t.strip() for t in texts), "缺少完整文字分镜。")
        shots = []
        for i,t in enumerate(texts,1):
            cut = next((c for c in cuts if c.get("shot")==i), {})
            duration = (cut.get("timeline_end") or 0) - (cut.get("timeline_start") or 0)
            shots.append(dict(id="orig"+str(i),origin=i,text=t,locks=[],
                              duration=round(duration,2) if positive(duration) else 5))
        history.append(dict(label="采用版" if job else "原始分镜",input="",at=p["updated"],shots=shots))
    if not job:
        for frame in p["first_frames"]:
            if frame["selected"] and frame["shot"] <= len(history[-1]["shots"]):
                origin = history[-1]["shots"][frame["shot"]-1].get("origin")
                if origin:
                    images[str(origin)] = frame["image"]["url"]
    if ve_assist.exists(db,"ve_direction"):
        board = ve_assist.digest(ve_assist.source(p)[0])
        row = db.execute("SELECT body FROM ve_direction WHERE project=? AND board=?",(p["id"],board)).fetchone()
        if row:
            for i,item in json.loads(row[0]).get("story",{}).items():
                if i.isdigit() and 0 < int(i) <= len(history[-1]["shots"]):
                    origin = history[-1]["shots"][int(i)-1].get("origin")
                    if origin:
                        story[str(origin)] = item
    return dict(key=key,source=("采用版 · 另存为待拍草稿" if job else "待确认分镜"),
                history=history,images=images,story=story)


def validate_locks(previous, shots, protected, orientation, intentional):
    """Locks bind a literal from the original shot to that stable shot ID."""
    old = {s["id"]: s for s in previous["shots"]}
    current = {s["id"]: s for s in shots}
    saved = previous.get("protected", {})
    locked = {i for i, s in current.items() if s["locks"]}
    require(isinstance(protected, dict) and set(protected) == locked, "请核对已锁定镜头及其原文。")
    for identity in locked:
        fields = protected[identity]
        shot = current[identity]
        require(isinstance(fields, dict) and set(fields) == set(shot["locks"]), "锁定项与原文不匹配。")
        for key, value in fields.items():
            require(isinstance(value, str) and value.strip()
                    and value in shot["text"] and value in old.get(identity, shot)["text"],
                    "锁定项须对应修改前后均保留的原文。请先保存修改，再单独锁定。")
            require(saved.get(identity, {}).get(key, value) == value, "更改锁定内容前，请先单独解除锁定。")
    unlocking = False
    for identity, shot in old.items():
        if not shot["locks"]:
            continue
        require(identity in current, "请先解除锁定，再删除或替换镜头。")
        if set(shot["locks"]) - set(current[identity]["locks"]):
            unlocking = True
    if unlocking:
        # The unlock request itself may not rewrite a shot or replace its source.
        require(not orientation and not intentional and list(current) == list(old)
                and all(set(current[i]["locks"]) <= set(old[i]["locks"])
                        and all(current[i].get(k) == old[i].get(k) for k in ("origin", "text", "duration"))
                        and current[i].get("parents", []) == old[i].get("parents", []) for i in old),
                "请先单独保存解除锁定，再修改分镜。")


def build_revision(state, shots, label, text, stamp, intentional=None, protected=None):
    entry = dict(label=label, input=text, at=stamp(), shots=shots)
    if protected:
        entry["protected"] = protected
    if intentional:
        entry["intentional"] = intentional
    studio = dict(key=state["key"],entry=entry)
    if len(state["history"]) == 1:
        studio["base"] = state["history"][0]
    # Keep the verified records available after editing or reopening the draft.
    studio.update(images=state["images"],story=state["story"])
    return studio


def mapped(shots, texts, indices):
    require(len(indices)==len(texts) and all(type(n) is int and 0<=n<=len(shots) for n in indices))
    return [dict(shots[n-1],text=t) if n else dict(id=uuid.uuid4().hex, text=t,
            duration=5,origin=None,locks=[]) for n,t in zip(indices,texts)]


def remap_frames(db, p, source, new, note):
    """Do not attach a selected frame to a different subject after inserts or moves."""
    selected = {s["shot"]:s for s in p["first_frames"] if s["selected"]}
    previous = {s["id"]: i for i,s in enumerate(source,1)}
    for i,frame in selected.items():
        if i > len(new) or previous.get(new[i-1]["id"]) != i or p["status"]=="completed":
            note(db,p["id"],"assistant","原首帧已保留，请按新镜序重新选用。","frame_selected",
                 {"shot":i,"version":None})


def save(db,p,state,shots,text,label,orientation,intentional=None,protected=None):
    from .app import note, stamp, encode, preview_estimate
    before = state["history"][-1]["shots"]
    # A shifted index is not an edit. Bind "刚才那个" to the new location
    # of actual new or changed content rather than every shifted shot.
    by_id = {s["id"]: s for s in before}
    changed = [i for i,s in enumerate(shots,1) if by_id.get(s["id"]) != s]
    validate_locks(state["history"][-1],shots,protected if protected is not None else {},orientation,intentional)
    studio = build_revision(state,shots,label,text,stamp,intentional,protected)
    texts = [s["text"] for s in shots]
    outline = p["outline"] or texts[0][:180]
    if p["status"]=="completed":
        row = db.execute("SELECT snapshot FROM jobs WHERE id=? AND project=?",
                         (p["active_version_job"],p["id"])).fetchone()
        outline = json.loads(row[0]).get("outline") or texts[0][:180]
    if orientation:
        memory._set_choice(db,p["owner"],p["id"],"storyboard","aspect_ratio",orientation,False)
    remap_frames(db,p,before,shots,note)
    db.execute("UPDATE projects SET status='awaiting',phase='',outline=?,shots=?,updated=? WHERE id=?",
               (outline,encode(texts),stamp(),p["id"]))
    note(db,p["id"],"assistant",label,"proposal",
         dict(outline=outline,shots=texts,studio=studio,edited_shots=changed,
              estimate=preview_estimate(db,p["id"],len(shots))))


def suggest(history, prefs, branch):
    from . import planner
    if branch is None:
        return planner.discuss(history,prefs)
    system = ("你是离线分镜编剧。为指定位置续写三个不同方向，每个方向仅一个可直接拍摄的镜头。"
              "保留人物、场景、方向和道具，衔接候选分支，不重述前镜。只交付文字，禁止声称已制作。")
    data = planner._complete(system, [{"role":"user","content":json.dumps(branch,ensure_ascii=False)}],
                             planner._object({"shots":planner._array(planner._text,1,3)}),480)
    require(isinstance(data.get("shots"),list) and 1<=len(data["shots"])<=3)
    choices = list(dict.fromkeys(s.strip() for s in data["shots"] if isinstance(s,str) and s.strip()
                                 and len(s)<=180 and s.strip() not in branch["分镜"]+branch["候选分支"]))
    require(1<=len(choices)<=3, "没有取得新的候选内容，请改写后重试。")
    return {"choices":choices}


async def handle(ws, request):
    from .app import check_instruction
    require(request.content_type=="application/json" and not request.query_string)
    try:
        body = await request.json()
    except ValueError as exc:
        raise web.HTTPBadRequest(text="草稿格式无效。") from exc
    require(isinstance(body,dict))
    action = body.get("action")
    require(action in ("open","save","suggest","continue"))
    def current(db):
        p = ws.project_detail(db,ws.project(request,db))
        if not p.get("draft_token") or body.get("token") != p["draft_token"]:
            raise web.HTTPConflict(text="项目、来源版或协议已变化，请重新打开分镜编辑。")
        return p
    def respond(data):
        return web.json_response(data,headers={"Cache-Control":"no-store"})
    with ws.db() as db:
        p = current(db)
        state = view(db,p)
        state["token"] = body["token"]
        if action=="open":
            return respond(state)
        before = state["history"][-1]["shots"]
        known = {s["id"]:s["origin"] for h in state["history"] for s in h["shots"]}
        text = body.get("input","")
        require(isinstance(text,str) and len(text)<=800 and "\0" not in text)
        check_instruction(text)
        if action=="save":
            shots = validate(body.get("shots"),known,check_instruction)
            label, aspect = body.get("label","调整分镜"),body.get("orientation","")
            require(isinstance(label,str) and 0<len(label)<=120 and aspect in ("","横屏","竖屏"))
            check_instruction(label)
            intentional = body.get("intentional",[])
            require(isinstance(intentional,list) and len(intentional)<=12 and
                    all(any(s["id"]==k for s in shots) for k in intentional))
            require(shots!=before or aspect or body.get("fork") is True,"草稿没有变化。")
            protected = body.get("protected", {})
            require(isinstance(protected, dict))
            save(db,p,state,shots,text,label,aspect,intentional,protected)
            return respond({"ok":True})
        ids = body.get("selected",[])
        require(isinstance(ids,list) and len(ids)<=12 and all(isinstance(i,str) for i in ids))
        positions = [i for i,s in enumerate(before,1) if s["id"] in ids]
        require(len(positions)==len(ids))
        texts = [s["text"] for s in before]
        for t in texts:
            check_instruction(t)
        branch = None
        if action=="continue":
            trail = body.get("branch",[])
            require(len(ids)==1 and isinstance(trail,list) and len(trail)<=12)
            for t in trail:
                require(isinstance(t,str) and 1<=len(t)<=800)
                check_instruction(t)
            require(sum(map(len,texts+trail))<=4200,"分镜或分支过长，请缩短后续写。")
            branch = {"分镜":texts,"续写位置":positions[0],"候选分支":trail}
        else:
            require(text.strip())
        history = [dict(role="assistant",content="\n".join(texts),proposal_shots=texts,
                        proposal_shot_count=len(texts),proposal_outline=p["outline"] or texts[0],
                        edited_shots=next((m["payload"].get("edited_shots",[]) for m in reversed(p["messages"])
                                          if m["kind"]=="proposal"),[]) if p["status"]=="awaiting" else []),
                   dict(role="user",content=text,selected_shots=positions)]
    try:
        async with ws._text_model:
            with ws.db() as db:
                current(db)
            data = await asyncio.to_thread(suggest,history,p["preferences"]["effective"],branch)
    except (RuntimeError,ValueError,KeyError,TypeError,OSError) as exc:
        raise web.HTTPUnprocessableEntity(text="未取得有效建议。已保留原稿，可手动编辑。") from exc
    with ws.db() as db:
        current(db)
    if branch is not None:
        for t in data["choices"]:
            check_instruction(t)
        return respond(data)
    if not data.get("ready"):
        return respond({"reply":data.get("reply") or "请说明要修改的镜头。"})
    intent = data.get("intent") or {}
    source = intent.get("source")
    if source is None:
        require(len(data["shots"])==len(before),"范围不明确，请说明要增减的镜头。")
        source = list(range(1,len(before)+1))
    shots = validate(mapped(before,data["shots"],source),known,check_instruction)
    changed = [i for i, (s, old) in enumerate(zip(shots, source), 1)
               if not old or before[old-1]["text"] != s["text"]]
    require(not intent.get("clarify") and changed == intent.get("edited",changed),
            "建议的修改目标不完整，请确认镜号。")
    if positions:
        selected = set(positions)
        require(all(not source[i-1] or source[i-1] in selected for i in changed)
                and not (set(range(1,len(before)+1)) - set(source) - selected),
                "建议超出所选镜头，原草稿已保留。")
    require(shots != before or intent.get("orientation"), "未取得有效修改，原草稿已保留。")
    return respond({"shots":shots,"orientation":intent.get("orientation",""),"reply":data["reply"]})
