"""Shot-scoped first-frame versions saved in the project conversation."""

import json
import re


def versions(db, project):
    candidates, selected = [], {}
    for kind, raw in db.execute(
        "SELECT kind,payload FROM messages WHERE project=? AND kind IN ('frame_candidate','frame_selected') ORDER BY id",
        (project,),
    ):
        data = json.loads(raw)
        if kind == "frame_candidate":
            candidates.append(data)
        else:
            selected[data["shot"]] = data["version"]
    for candidate in candidates:
        candidate["selected"] = selected.get(candidate["shot"]) == candidate["version"]
    return candidates


_NUMBER = r"[\d一二两三四五六七八九十]+"
_SHOT = re.compile(rf"第\s*({_NUMBER})\s*(?:个)?镜(?:头)?")
_VERSION = re.compile(rf"第\s*({_NUMBER})\s*(?:个)?版(?:本)?")
_SOURCE = rf"第\s*(?P<source>{_NUMBER})\s*镜(?:头)?(?:的)?(?:已确认的?|当前采用的?)?首帧(?:图)?(?:第\s*(?P<version>{_NUMBER})\s*版)?"
_DEST = rf"第\s*(?P<target>{_NUMBER})\s*镜(?:头)?"
_CROSS_EDIT = re.compile(rf"(?:编辑|修改){_DEST}首帧\s*[，,]\s*(?:参考|基于){_SOURCE}\s*[：:]\s*(?P<prompt>.+)", re.S)
_CROSS_REUSE = re.compile(rf"{_DEST}(?:首帧)?(?:直接)?(?:沿用|复用){_SOURCE}")
_SAME_PERSON = re.compile(
    rf"(?:^|[，,。；;：:])\s*(?:请)?(?:跟|与|和|参考|沿用)\s*第?\s*(?P<source>{_NUMBER})\s*镜(?:头)?"
    rf"(?:\s*的?\s*首帧(?:图)?)?(?:\s*第\s*(?P<version>{_NUMBER})\s*版)?\s*"
    r"(?:的|是|保持|使用|用)?\s*(?:同一?(?:个|位)?人(?:物)?|同一?(?:个|位)?角色|人物(?:保持)?一致|"
    r"(?:人物|角色)相同|(?:能够|能|可以)?(?:串联|衔接))(?=$|[\s，,。；;！!])"
)


def _cross_shot(db, project, match, ordinal, *, target=None, instruction=None):
    action = "reuse" if match.re is _CROSS_REUSE else "edit"
    if target is None:
        target = ordinal(match["target"])
    source = ordinal(match["source"])
    count = max(1, len(json.loads(project["shots"])))
    if not (1 <= target <= count and 1 <= source <= count):
        raise ValueError("请指定当前分镜中的有效镜号。")
    candidates = versions(db, project["id"])
    items = [v for v in candidates if v["shot"] == source]
    chosen = next((v for v in items if v["version"] == ordinal(match["version"])), None) if match["version"] else next(
        (v for v in items if v["selected"]), None)
    if not chosen:
        raise ValueError(f"第 {source} 镜没有对应的首帧，请先确认一个版本或指定已有版号。")
    return {"action": action, "shot": target, "version": 1 + sum(v["shot"] == target for v in candidates),
            "source": dict(kind="candidate", shot=source, version=chosen["version"], image=chosen["image"]),
            "item": chosen, "instruction": instruction or (
                match["prompt"].strip() if action == "edit" else chosen["instruction"])}


def interpret(db, project, text, ordinal):
    """Only take over an unqualified adjustment if this project already has an image."""
    line = text.strip().rstrip("。！!").strip()
    line = re.sub(r"^(?:请|帮我)", "", line, count=1)
    cross = _CROSS_EDIT.fullmatch(line) or _CROSS_REUSE.fullmatch(line)
    if cross:
        return _cross_shot(db, project, cross, ordinal)
    parts = re.split(r"[：:，,。；;]", line, maxsplit=1)
    head, details = parts[0], parts[1] if len(parts) == 2 else ""
    shot = _SHOT.search(head)
    version = _VERSION.search(head)
    command = re.sub(r"\s+", "", _VERSION.sub("", _SHOT.sub("", head)))
    if re.fullmatch(r"(?:生成|制作|画|建立|创建)(?:一张|一版|一幅|一下)?(?:分镜)?首帧(?:图)?", command):
        action = "generate"
    elif re.fullmatch(r"(?:采用|确认|选用|选定|选择)(?:使用)?(?:这张|这版|该版|这一版|这个版本|候选)?(?:首帧|图像|图片|图)?", command) and (
        "首帧" in head or "图" in head or "这张" in head or version
    ):
        action = "select"
        if version and not any(word in head for word in ("首帧", "图", "候选")):
            last = db.execute("SELECT kind FROM messages WHERE project=? AND role='assistant' AND "
                              "kind IN ('video','saved_video','export','frame_candidate','frame_selected','proposal') "
                              "ORDER BY id DESC LIMIT 1", (project["id"],)).fetchone()
            if not last or not last["kind"].startswith("frame_"):
                return None
    elif re.fullmatch(r"(?:用|使用|采用|选用|确认|将|让|把|按|以)?(?:这张|这版|当前|已确认的|确认的|选定的|选中的|采用的)?(?:首帧|图像|图片|图)?(?:并|来)?(?:直接|开始)?(?:拍动|动起来|生成视频|拍成视频)", command):
        action = "animate"
    elif re.fullmatch(r"(?:编辑|修改|调整|重做)(?:当前|这张|这版)?(?:首帧|首帧图|参考图)", command):
        action = "edit"
    elif re.fullmatch(r"(?:查看|看看|显示)(?:当前|采用的|已确认的)?(?:首帧(?:图)?|首帧版本|首帧候选)", command):
        action = "inspect"
    elif re.match(r"^(?:(?:把|将)?(?:镜头|取景|景别)(?:再)?(?:拉远|拉近|推近|改为|改成|换成)|"
                  r"(?:把|将)(?:杯柄|杯子|道具|人物|手位|手指|背景|光线|手)(?:转向|移到|移向|移至|放到|移开|改成|换成|调整)|"
                  r"拉远|拉近|推近|(?:改成|换成)(?:中景|近景|全景))", command):
        action = "edit"
        details = _SHOT.sub("", line, count=1).lstrip(" ，,。") if line.startswith("第") and shot else line
    else:
        return None
    candidates = versions(db, project["id"])
    if action == "animate" and not candidates and not any(token in head for token in ("首帧", "这张", "拍动")):
        return None
    if action == "inspect" and not candidates:
        return None
    if action == "edit" and not (candidates or project["reference_id"] or "首帧" in command or "参考图" in command):
        return None
    if shot:
        index = ordinal(shot[1])
    else:
        recent = db.execute(
            "SELECT json_extract(payload,'$.shot') FROM messages "
            "WHERE project=? AND kind IN ('frame_selected','frame_candidate') ORDER BY id DESC LIMIT 1",
            (project["id"],),
        ).fetchone()
        index = recent[0] if recent else 1
    shots = json.loads(project["shots"])
    if index < 1 or index > max(1, len(shots)):
        raise ValueError("请指定当前分镜中的有效镜号。")
    # An explicit person reference overrides the target's current selection.
    # The editor receives only one image, so never silently fall back to another.
    if action in {"edit", "generate"} and (links := list(_SAME_PERSON.finditer(details))):
        if len(links) != 1 or version or not shot:
            raise ValueError("请明确一个目标镜头和一张参考图，例如「编辑第2镜首帧，参考第1镜首帧第1版：推近到中景」。")
        link = links[0]
        if ordinal(link["source"]) == index:
            raise ValueError("请指定另一个镜头作为人物参考，或直接指定本镜要编辑的首帧版本。")
        remaining = (details[:link.start()] + details[link.end():]).strip(" ，,。；;")
        brief = shots[index - 1] if shots else ""
        if isinstance(brief, dict):
            brief = brief.get("action") or brief.get("title", "")
        instruction = "严格保留参考图中同一人物的面容、发型、服装和配饰，保持场景连续。"
        instruction += remaining or brief
        return _cross_shot(db, project, link, ordinal, target=index, instruction=instruction)
    items = [item for item in candidates if item["shot"] == index]
    chosen = None
    if version:
        chosen = next((item for item in items if item["version"] == ordinal(version[1])), None)
        if not chosen:
            raise ValueError(f"第 {index} 镜找不到这版首帧，请查看该镜的首帧候选。")
    elif action == "select" and items:
        chosen = items[-1]
    else:
        chosen = next((item for item in items if item["selected"]), None)
    if action in {"select", "animate", "inspect"}:
        if not chosen and action == "inspect" and items:
            chosen = items[-1]
        if not chosen:
            raise ValueError("请先确认一版首帧，或点名要采用的镜号和首帧版号。")
    if action == "edit" and not details.strip():
        raise ValueError("请说出要怎样修改首帧，例如「拉远到中景」。")
    binding = None
    if chosen:
        binding = {k: chosen[k] for k in ("shot", "version", "image")}
        binding["kind"] = "candidate"
    elif project["reference_id"]:
        asset = db.execute("SELECT id,name,sha256 FROM assets WHERE project=? AND id=?",
                           (project["id"], project["reference_id"])).fetchone()
        if asset:
            binding = {"kind": "upload", "image": dict(asset, url=f"/api/projects/{project['id']}/assets/{asset['id']}")}
    if action == "edit" and not binding:
        raise ValueError("请选择要编辑的首帧版本，或上传参考图。")
    brief = shots[index - 1] if shots else project["outline"]
    if isinstance(brief, dict):
        brief = brief.get("action") or brief.get("title", "")
    if action == "generate" and not details and project["outline"] and project["outline"] != brief:
        brief = f"{project['outline']}\n第 {index} 镜：{brief}"
    if not brief and chosen:
        original = next((item for item in items if item["version"] == 1), chosen)
        brief = original["instruction"]
    if action == "generate" and not (details.strip() or brief):
        raise ValueError("请在「生成首帧」后写下分镜内容，或先在聊天中确定拍摄安排。")
    if (action == "generate" and not chosen and len(shots) > 1 and
            re.search(r"同一(?:场景|房间|人物|位|间|人)|同场景|相同机位|same (?:scene|room|person|subject)", details, re.I)):
        related = [v for v in candidates if v["selected"] and v["shot"] != index]
        if related:
            chosen = min(related, key=lambda v: (abs(v["shot"] - index), v["shot"]))
            binding = dict(kind="candidate", shot=chosen["shot"], version=chosen["version"], image=chosen["image"])
            action = "edit"
    return {"action": action, "shot": index, "item": chosen, "source": binding,
            "instruction": details.strip() or brief, "version": len(items) + 1}
