"""A stored handoff is a choice for one adjacent pair, never permission to render.

Frame numbers are zero-based source positions. Draft intents have no pixels.
The original cut is retained on a pickup. Moving it uses a separate rolling cut.
"""
import asyncio
import hashlib
import io
import json
import math
import re
import subprocess

from aiohttp import web
from PIL import Image, ImageFilter, ImageStat

from . import edit_clock, frames, rolling_cut, visual_match
from .recovery import digest, write_json


LABELS = {"auto": "自动判断", "continuous": "连续拍摄", "inherit": "状态继承", "independent": "独立拍摄"}
LINKED = {"continuous", "inherit"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _selected(project, right):
    return next((v for v in project["first_frames"] if v["shot"] == right and v["selected"]), None)


def _identity(item):
    if item:
        return {"version": item["version"], "sha256": item["image"]["sha256"]}


def _saved(detail, board):
    """Use message history to preserve old boards, undo, and update the normal stale-token guard."""
    choices = {}
    for row in detail["messages"]:
        if row["kind"] == "handoff":
            item = row["payload"]
            if (item.get("board") == board and item.get("project") == detail["id"]
                    and item.get("owner") == detail["owner"]):
                choices[str(item["left"])] = item
    return choices


def _recheck(film, left, link):
    if not film or not link or link.get("mode") not in LINKED:
        return ""
    cuts = film.get("cuts") or []
    if len(cuts) <= left:
        return "剪辑依据不完整"
    track = cuts[left-1]
    if (link.get("left") != left or link.get("right") != left + 1
            or any(track.get(k) != link.get(k) for k in ("source_sha256", "in_frame", "out_frame_exclusive", "fps"))
            or track.get("prop_match") or track.get("horizontal_flip")
            or film["shots"][left-1]["video"].get("id") != link.get("previous_asset")
            or (link.get("right_in") is not None and link["right_in"] != cuts[left]["in_frame"])):
        return "来源或选段已变，请重新核对接点"
    return ""


def downstream(links, left):
    result = []
    while links.get(str(left), {}).get("mode") in LINKED:
        result.append({"shot": left + 1, "reason": "直接受影响" if not result else "可能相关"})
        left += 1
    return result


def describe(ws, db, p, detail):
    state = ws.continuity_board(db, detail)
    if not state:
        return
    _, board, film, count = state
    choices = _saved(detail, board)
    links = {}
    stale = False
    for left in range(1, count):
        item = (film and film["shots"][left].get("handoff")) or {}
        saved = choices.get(str(left), {})
        selected = saved or item
        mode = selected.get("mode", "auto")
        review = _recheck(film, left, item)
        if not review and stale and mode in LINKED:
            review = "上游接点发生变化，请检查本镜"
        if saved and saved.get("selection") != _identity(_selected(detail, left+1)):
            review = "首帧选择已改变，请重新确认"
        stale = bool(review)
        links[str(left)] = dict(mode=mode, label=LABELS.get(mode, "自动判断"), review=review,
                                saved=bool(saved), actual=item.get("mode"), frame=selected.get("frame_index"),
                                hint=selected.get("hint", ""))
    detail["handoffs"] = links


def _intent(project, board, data):
    return dict(owner=project["owner"], project=project["id"], board=board, left=data["left"], right=data["right"],
                job=data["job"], selection=_identity(_selected(project, data["right"])),
                replace=data.get("replace", False), mode=data["mode"], hint=data.get("hint", "").strip())


def attach(ws, db, p, snapshot):
    """Capture only this exact unfinished proposal, immediately before creating its job."""
    if p["status"] != "awaiting":
        return
    detail = ws.snapshot(db, p)
    state = ws.continuity_board(db, detail)
    if not state or state[2]:
        return
    actions = _saved(detail, state[1])
    for action in actions.values():
        if action["mode"] in LINKED:
            current = _identity(snapshot.get("selected_frames", {}).get(str(action["right"])))
            if current != action["selection"] or (current and not action["replace"]):
                raise web.HTTPConflict(text="本镜已选首帧有变化，请重新确认接续方式。")
            if snapshot.get("video_model") not in ("h3", "auto"):
                raise web.HTTPConflict(text="当前接续实拍需要 H3，请重新选择接续方式。")
    if actions:
        snapshot["handoff_actions"] = actions


def derive(snapshot):
    """A retake, slip or roll never inherits a previous job's permission to relink."""
    snapshot.pop("handoff_actions", None)
    snapshot.pop("auto_edit_indices", None)
    snapshot.pop("kept_handoffs", None)
    for binding in (snapshot.get("selected_frames") or {}).values():
        if binding.pop("handoff", None):
            binding.pop("cut_frame", None)


def guard_pickup(db, project, snapshot):
    """A normal retake has no authority to reuse an obsolete handoff image."""
    picks = set(snapshot.get("pickup_indices", ()))
    bindings = snapshot.get("selected_frames", {})
    needed = {i for i in picks if bindings.get(str(i), {}).get("kind") == "handoff"}
    if not needed:
        # Ordinary pre-handoff jobs and explicitly reselected openings are unchanged.
        return
    conflict = "原衔接帧的来源或选段已变化。请先重新选择接点，或明确使用本镜已确认的首帧。"
    rows = db.execute("""SELECT payload FROM messages WHERE project=? AND kind='video'
                         AND json_extract(payload,'$.job')=? LIMIT 2""",
                      (project, snapshot["source_job"])).fetchall()
    if len(rows) != 1:
        raise web.HTTPConflict(text=conflict)
    film = json.loads(rows[0][0])
    keep = {}
    stale = False
    try:
        shots = film["shots"]
        for i in range(2, max(needed)+1):
            link = shots[i-1].get("handoff") or {}
            linked = link.get("mode") in LINKED
            stale = linked and (stale or i-1 in picks or bool(_recheck(film, i-1, link)))
            if i not in needed:
                continue
            binding = bindings[str(i)]
            if (not linked or stale or link["project"] != project or binding["shot"] != i
                    or binding["image"]["sha256"] != link["selected_sha256"]
                    or shots[i-2]["video"]["sha256"] != link["source_sha256"]
                    or shots[i-1]["video"]["sha256"] != film["cuts"][i-1]["source_sha256"]
                    or shots[i-2]["index"] != i-1 or shots[i-1]["index"] != i
                    or (link["mode"] == "continuous" and link["frame_index"] != link["out_frame_exclusive"] - 1)):
                raise web.HTTPConflict(text=conflict)
            keep[str(i)] = link
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise web.HTTPConflict(text=conflict) from exc
    if len(keep) != len(needed):
        raise web.HTTPConflict(text=conflict)
    # Provenance only. No new handoff action is attached or scheduled.
    snapshot["kept_handoffs"] = keep


def _rule(a, b, opening, planned, protected):
    from . import cut_continuity as cc, storyboard_frames as storyboard
    if protected:
        return "independent", "本镜已有采用首帧，自动判断会保留它。"
    if not cc._continuous(a, b):
        return "independent", "场景、轴线或时间未能确认连续。"
    if cc.same_camera(a, b, opening, planned):
        return "continuous", "场景相同，机位和开场构图匹配。"
    before, after = storyboard.framing(a), storyboard.framing(b)
    if before and after and after > before and cc._state_continues(a, b):
        return "inherit", "同场景推近，建议裁切并核对人物与道具。"
    return "independent", "机位或动作衔接依据不足，保留本镜开场。"


def _window(track):
    start, stop, total = (track[k] for k in ("in_frame", "out_frame_exclusive", "source_frames"))
    limit = track.get("terminal_blend", {}).get("first_excluded_frame", total)
    _require(all(type(v) is int for v in (start, stop, total, limit)) and 0 <= start < stop <= limit <= total,
             "源片取用区间或混帧边界不正确。")
    _require(not track.get("prop_match") and not track.get("horizontal_flip"),
             "道具校正或水平翻转需要单独核对，请先使用画面检查。")
    edit_clock.length(track)
    return start, stop - 1, limit - 1


def _display_offset(track, pos):
    """A source frame skipped during fitting cannot be reached by a roll."""
    order = edit_clock.selected(track)
    if pos >= order[-1]:
        return pos - order[-1]
    try:
        return order.index(pos) + 1 - len(order)
    except ValueError:
        return None


def _decode(path, track, pos):
    start, _, last = _window(track)
    _require(type(pos) is int and start <= pos <= last, "所选帧超出取用与可用余帧范围。")
    from .editing import probe_video
    from fractions import Fraction
    info = probe_video(path)
    size = (info["width"], info["height"])
    _require(max(size) <= 4096 and min(size) >= 8 and math.prod(size) <= 4096*2160
             and list(size) == track["size"] and Fraction(info["avg_frame_rate"]) == Fraction(track["fps"])
             and int(info["nb_frames"]) == track["source_frames"], "源片尺寸、帧率或总帧数与剪辑回执不符。")
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                          "-f", "mov", "-threads", "1", "-i", str(path), "-map", "0:v:0",
                          "-vf", f"select=eq(n\\,{pos})", "-frames:v", "1", "-pix_fmt", "rgb24",
                          "-f", "rawvideo", "pipe:1"], check=True, capture_output=True, timeout=50,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    _require(len(raw) == math.prod(size)*3, "所选帧无法解码，请重新定位。")
    return Image.frombytes("RGB", size, raw)


def _image(frame, inherit):
    # Explicit inheritance is a centred, aspect-preserving cut-in, never a redraw.
    w, h = frame.size
    units = math.gcd(w, h)
    step = max(1, round(units*.8)) if inherit else units
    cw, ch = (w//units)*step, (h//units)*step
    x, y = (w-cw)//2, (h-ch)//2
    box = [x, y, x+cw, y+ch]
    return frame.crop(box), box


def _png(frame):
    buf = io.BytesIO()
    frame.save(buf, "PNG")
    return buf.getvalue()


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _tail_pair(a, b):
    """Keep the comparison within a single shot, even across a bad last frame.

    A sharp new composition can be a different scene or a foreground obstacle.
    Compare low frequencies after compensating a supported pan. This is a
    conservative screen-space check, not eye, pose or object recognition.
    """
    import numpy as np
    delta = visual_match._shift(a, b)
    if delta is not None:
        dx, dy = delta
        h, w = a.shape
        keep = (slice(max(0, dy), min(h, h + dy)), slice(max(0, dx), min(w, w + dx)))
        a = np.roll(a, (dy, dx), axis=(0, 1))[keep]
        b = b[keep]
    # Downweight tiny texture changes and defocus; reject inadequate contrast
    # or a substantial unexplained change in the remaining image.
    def coarse(raw):
        h, w = raw.shape
        return raw[:h//4*4, :w//4*4].reshape(h//4, 4, w//4, 4).mean(axis=(1, 3))
    x, y = coarse(a), coarse(b)
    if min(x.std(), y.std()) < 3:
        return False
    change = np.abs(x-y)
    # A small high-contrast occluder can pass an average-only check.
    return bool(change.mean() < .55*max(x.std(), y.std()) and (change > 64).mean() < .08)


def _eye_outliers(frames):
    """Flag a brief bilateral change on a steady face, not a diagnosis of blinking."""
    import numpy as np
    from .editing import _eye_region
    if len(frames) < 5 or min(frames[0].size) < 80:
        return set()
    # Reuse the same face locator as reaction timing. Require a stationary
    # neighbourhood and a majority reference, so a turn or a pan is ignored.
    w,h = frames[0].size
    scale = min(1., 256/max(w,h))
    size = round(w*scale), round(h*scale)
    if min(size) < 64:
        return set()
    mono = [np.asarray(im.convert("L").resize(size,Image.Resampling.BILINEAR)) for im in frames]
    try:
        box = _eye_region(mono[len(mono)//2])
    except (ValueError, OSError):
        return set()
    if not box:
        return set()
    x,y,r,b = box
    if r-x < 32 or b-y < 15 or b+(b-y)//2 > size[1]:
        return set()
    patch = np.stack([m[y:b+(b-y)//2,x:r] for m in mono]).astype(float)
    ref = np.median(patch,axis=0)
    if ref.std() < 10:
        return set()
    diff = patch - ref
    diff = np.abs(diff - np.median(diff,axis=(1,2))[:,None,None])
    half = (r-x)//2
    a,z = (b-y)//3, 5*(b-y)//6
    outside = np.concatenate((diff[:,:a],diff[:,z:]),axis=1).mean(axis=(1,2))
    both = np.minimum(diff[:,a:z,:half].mean(axis=(1,2)),diff[:,a:z,half:].mean(axis=(1,2)))
    changed = np.flatnonzero((outside < 5) & (both > np.maximum(10,4*outside)))
    if len(changed) > 2 or (len(changed)==2 and changed[1]-changed[0]!=1):
        return set()
    return set(map(int,changed))


def _suggest(path, track):
    import numpy as np
    _, end, _ = _window(track)
    indices = list(edit_clock.selected(track)[-7:])
    begin = indices[0]
    decoded = visual_match._frames(path, begin, end+1)
    _require(len(decoded) == end+1-begin, "镜尾帧不完整。")
    seq = [decoded[pos-begin] for pos in indices]
    size = tuple(round(v*min(1,168/max(seq[0].size))) for v in seq[0].size)
    values = []
    previous = None
    for pos, frame in reversed(list(zip(indices, seq))):
        image = frame.convert("L")
        stat = ImageStat.Stat(image)
        if (min(size) < 20 or not 15 < stat.mean[0] < 240 or stat.stddev[0] < 8):
            break
        current = np.asarray(image.resize(size, Image.Resampling.BILINEAR), dtype=float)
        if previous is not None and not _tail_pair(previous, current):
            break
        edge = image.filter(ImageFilter.FIND_EDGES)
        score = ImageStat.Stat(edge.crop((2, 2, edge.width-2, edge.height-2))).mean[0]
        values.append((score, pos))
        previous = current

    default = values[0][0] if values else None
    flagged = set()
    if len(values) >= 5:
        last = seq[-len(values):]
        flagged = {indices[i-len(last)] for i in _eye_outliers(last)}
        values = [(value, n) for value,n in values if n not in flagged]
    candidate = score = motion = None
    reason = "剪出点附近缺少可连续比对的画面，请手动选帧。"
    if len(values) >= 2:
        # A small score change alone is not a reason to move the endpoint.
        best = max(score for score, _ in values)
        threshold = default + max(1, .1*default)
        if end in flagged:
            score, candidate = next((s, n) for s,n in values if s >= .95*best)
            reason = "剪出帧的双眼区域有短暂变化，可能是眨眼或遮挡。建议先对照邻帧，原剪出点保留。"
        elif best > threshold:
            # Stay as close to the cut as possible among comparably clear frames.
            score, candidate = next((s, pos) for s, pos in values if s > threshold and s >= best*.95)
            reason = "同一构图中有更清晰的邻帧，可先查看再决定是否使用。"
        else:
            candidate, score = end, default
            reason = "相邻帧没有明显的细节优势，建议保留当前剪出帧。"
    # Exactly the two intervals ending at the cut must support the motion.
    # Four frames would allow an older pair to mask a stopped or hidden tail.
    if len(values) >= 3 and not flagged.intersection(indices[-3:]):
        motion = visual_match._motion(seq[-3:], outgoing=True)
    tip = ""
    if motion:
        tip = "沿画面向" + motion["direction"] + "延续移动"
        motion["per_frame"] = round(math.hypot(*motion["vector"]), 2)
    return dict(candidate=candidate, candidate_reason=reason, sampled_source_frames=indices,
                eye_region_changes=sorted(flagged),
                best_score=round(score, 2) if score is not None else None,
                default_score=round(default, 2) if default is not None else None, motion=motion, hint=tip)


def _inspect(ws, pid, film, data, protected):
    from .app import film_versions
    from .cut_desk import _read
    from . import editing, publishing
    left = data["left"]
    job = data["job"]
    with ws.db() as db:
        version = next(v for v in film_versions(db, pid) if v['job'] == job and v['active'])
        movie = _read(ws, db, pid, film["video"], "video")
        receipt = _read(ws, db, pid, film["receipt"], "receipt")
        root = publishing.project_path(ws.home, pid, "productions/" + job)
        _require(movie.parent == root and receipt == root / editing.FILES["receipt"], "采用版与剪辑回执目录不同。")
        edit = json.loads(receipt.read_bytes())
        _require(edit["shots"] == film["cuts"] and len(edit["shots"]) == len(film["shots"])
                 and edit["exports"]["video"]["sha256"] == film["video"]["sha256"], "成片与剪辑记录不符。")
        limits = rolling_cut.limits(edit, left-1)
        row = db.execute("SELECT snapshot,plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                         (pid,job)).fetchone()
        _require(row and row["plan"], "未找到本版分镜方案。")
        plan, snapshot = json.loads(row["plan"]), json.loads(row["snapshot"])
        a, b = film["shots"][left-1:left+1]
        t, u = edit["shots"][left-1:left+1]
        _require(not edit.get("horizontal_flip") and not plan.get("horizontal_flip"), "请先核对水平镜像的接点。")
        _window(u)
        for shot, track in ((a,t), (b,u)):
            _require(shot["video"]["sha256"] == track["source_sha256"], "源片与本版选段不符。")
        source = _read(ws, db, pid, a["video"], "video")
        incoming = _read(ws, db, pid, b["video"], "video")
        opening = _read(ws, db, pid, a["first_frame"], "first_frame")
        planned = _read(ws, db, pid, b["first_frame"], "first_frame")
    start, end, last = _window(t)
    pos = data.get("frame", end)
    frame = _decode(source, t, pos)
    cropped, box = _image(frame, True)
    role, reason = _rule(*plan["shots"][left-1:left+1], opening, planned, protected)
    automatic = data["mode"] == "auto"
    mode = role if automatic else data["mode"]
    if pos != end and mode != "inherit":
        _require(data["action"] == "inspect", "改选帧仅可作姿态参考，或先另存移切候选并明确采用。")
    image = cropped if mode == "inherit" else frame
    with Image.open(planned) as im:
        im.thumbnail((640,640))
        planned_preview = visual_match._preview(im.convert("RGB"))
    evidence = dict(frame_index=pos, in_frame=start, out_frame_exclusive=end+1, fps=t["fps"],
                    source_sha256=t["source_sha256"], receipt_sha256=film["receipt"]["sha256"],
                    previous_asset=a["video"]["id"], next_asset=b["video"]["id"],
                    selected_sha256=_hash(_png(image)), decoded_rgb_sha256=_hash(frame.tobytes()),
                    crop=box if mode == "inherit" else None, applied=mode,
                    source_job=job, source_version=version["number"])
    result = dict(evidence, first=start, last=last, default=end, display_offset=_display_offset(t, pos),
                  left_image=visual_match._preview(frame),
                  crop_image=visual_match._preview(cropped), right_image=planned_preview, box=box,
                  size=list(frame.size), suggested=role, reason=reason, has_mix=bool(edit.get("music_mix")),
                  next_action=plan["shots"][left].get("start_state") or snapshot["shots"][left], **limits)
    if data.get("analyze"):
        result.update(_suggest(source, t))
        result["visible_image"] = visual_match._preview(_decode(incoming, u, u["in_frame"]))
    try:
        _preflight(snapshot, film, left+1)
    except ValueError as exc:
        result["unavailable"] = str(exc)
    return result, evidence


def _validate(data):
    fields = {"job", "token", "action", "left", "right", "mode", "frame", "replace", "hint", "analyze",
              "confirm", "preview_sha256"}
    if not (isinstance(data, dict) and set(data) <= fields
            and {"token","job","left","right","mode","action"} <= set(data)
            and isinstance(data["token"], str) and (data["job"] is None or isinstance(data["job"], str))
            and data["action"] in ("inspect", "save", "retake")
            and isinstance(data["mode"], str) and data["mode"] in LABELS
            and isinstance(data.get("hint", ""), str) and len(data.get("hint", "")) <= 120
            and ("frame" not in data or type(data["frame"]) is int)
            and all(type(data.get(k,False)) is bool for k in ("replace","analyze","confirm"))):
        raise web.HTTPBadRequest(text="请从相邻镜头的接续面板操作。")


def _preflight(snapshot, film, right):
    from . import compat07
    _require(not compat07.enabled(), "6 GB 试拍配置尚未验证接续制作。")
    _require(snapshot.get("mode") == "rough_cut" and len(snapshot["shots"]) == len(film["shots"]),
             "所选版本缺少可复用的完整分镜。")
    _require(snapshot.get("video_model") in ("h3", "auto"),
             "接续重拍需要本版使用已有的 H3 方案和可用的本地模型。")
    _require(not snapshot.get("prop_match"), "道具校正版本请先复核原片。")
    # Keep the adopted timeline. A source whose rolling cut changed a shot's
    # duration must give the replacement exactly that same duration.
    t = film["cuts"][right-1]
    from .edit_clock import length
    duration = length(t)/float(rolling_cut._rate(t))
    _require(1 <= duration <= 8 and float(rolling_cut._rate(t)) == 16, "本镜时长或帧率超出已验证的 H3 拍摄规格。")
    from .media import _dimensions
    _require(tuple(t["size"]) == _dimensions({"aspect_ratio":snapshot["preferences"].get("aspect_ratio","竖屏")}),
             "本版画幅不在接续重拍开放范围内。")
    return duration


def _submit(ws, db, project, film, action):
    from .app import check_snapshot, insert_job, uid, note, stamp
    from . import ve_params
    pid, source, right = project["id"], film["job"], action["right"]
    mode = action["applied"]
    _require(mode in LINKED, "独立拍摄无需接续，请在本镜直接修改。")
    _require("h3" in ve_params.available_models(), "本地 H3 模型不可用，未开始接续。")
    row = db.execute("SELECT snapshot,plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                     (pid, source)).fetchone()
    snapshot = json.loads(row["snapshot"])
    check_snapshot(snapshot)
    action["duration_seconds"] = _preflight(snapshot, film, right)
    derive(snapshot)
    for key in ("rolling_cut", "music_mix", "opening_schedule"):
        snapshot.pop(key, None)
    snapshot.update(source_job=source, targeted_retake=True, pickup_indices=[right], replaced_opening=right,
                    pickup_note=LABELS[mode] + "，仅更换本镜开场。" + action["hint"],
                    source_production={"job":source, "film_version":action["source_version"],
                                       "production":film.get("production"), "video_sha256":film["video"]["sha256"]},
                    handoff_actions={str(right-1):action})
    check_snapshot(snapshot)
    from .cut_desk import verify_revision_source
    verify_revision_source(ws, db, pid, snapshot)
    job = uid()
    insert_job(db, pid, job, snapshot)
    db.execute("UPDATE projects SET status='queued',phase='等待接续重拍',updated=? WHERE id=?", (stamp(),pid))
    note(db,pid,"assistant",f"从第 {action['source_version']} 版接续，只重拍第 {right} 镜，完成后另存候选。","confirmed",snapshot)
    return (pid, job, snapshot)


async def _run(ws, request, data):
    from .app import check_instruction, note, stamp
    action = data["action"]
    check_instruction(data.get("hint", ""))
    with ws.db() as db:
        project, _, board, film = ws.continuity_target(db, request, data)
        pid = project["id"]
        selected = _selected(project, data["right"])
        item = _intent(project, board, data)
    result = dict(waiting=True, protected=bool(selected))
    if film:
        result, evidence = await asyncio.to_thread(_inspect, ws, pid, film, data, bool(selected))
        result.update(waiting=False, protected=bool(selected))
        item.update(evidence)
    elif action == "retake" or "frame" in data:
        raise web.HTTPConflict(text="等待前镜选段完成，不能指定帧号或重拍。")
    if action != "inspect":
        if item["mode"] in LINKED and selected and not item["replace"]:
            raise web.HTTPConflict(text="请先明确是否改用衔接帧，已确认首帧将保留。")
        if film and item["mode"] in LINKED and data.get("preview_sha256") != item["selected_sha256"]:
            raise web.HTTPConflict(text="请先核对本版所选帧，再确认这一操作。")
        if action == "retake" and (data.get("confirm") is not True or item["mode"] not in LINKED):
            raise web.HTTPBadRequest(text="请明确确认本次接续和重拍范围。")
    with ws.db() as db:
        current, _, checked, target = ws.continuity_target(db, request, data)
        if checked != board or current["id"] != pid or _identity(_selected(current,data["right"])) != item["selection"]:
            raise web.HTTPConflict(text="镜序、版本或采用首帧已经改变，请重新打开。")
        if action == "retake":
            work = _submit(ws, db, current, target, item)
        if action == "save":
            note(db, pid, "assistant", f"第 {data['left']} → {data['right']} 镜已保存「{LABELS[item['mode']]}」。尚未开拍。",
                 "handoff", item)
            db.execute("UPDATE projects SET updated=? WHERE id=?", (stamp(),pid))
    if action == "retake":
        ws.start(ws.produce(*work))
    return result if action == "inspect" else {"saved": True, "queued": action == "retake"}


async def handle(ws, request):
    if request.content_type != "application/json" or request.query_string:
        raise web.HTTPBadRequest(text="请从接续面板操作。")
    try:
        data = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise web.HTTPBadRequest(text="请核对本次接续操作。") from exc
    _validate(data)
    if ws.tasks or ws.gpu.locked() or ws._cut_reader is not None:
        raise web.HTTPConflict(text="仍在处理其他任务，请稍后再试。")
    async def bounded():
        async with ws.gpu:
            return await _run(ws, request, data)
    task = ws._cut_reader = asyncio.create_task(bounded())
    ws.tasks.add(task)
    def clear(t):
        ws.tasks.discard(t)
        ws._cut_reader = None
        if not t.cancelled():
            t.exception()
    task.add_done_callback(clear)
    try:
        result = await asyncio.shield(task)
        return web.json_response(result,headers={"Cache-Control":"private, no-store","Vary":"Cookie"})
    except web.HTTPException:
        raise
    except (KeyError, TypeError, IndexError, ValueError, OSError, ArithmeticError, RuntimeError,
            subprocess.SubprocessError, StopIteration) as exc:
        message = str(exc) if type(exc) == ValueError and re.match("[一-鿿]",str(exc)) else "无法核实本版的素材或剪辑回执，请检查来源。"
        raise web.HTTPUnprocessableEntity(text=message) from exc


def _stage(path, track, mode, pos, folder, action):
    first, default, _ = _window(track)
    _require(mode in LINKED and (mode == "inherit" or default == pos), "接续帧与前镜剪出点不符。")
    _require(digest(path) == track["source_sha256"], "前镜源片摘要已改变。")
    frame = _decode(path, track, pos)
    image, box = _image(frame, mode == "inherit")
    data = _png(image)
    evidence = dict(source_sha256=track["source_sha256"], in_frame=first, out_frame_exclusive=default+1,
                    fps=track["fps"], frame_index=pos, selected_sha256=_hash(data),
                    decoded_rgb_sha256=_hash(frame.tobytes()), crop=box if mode=="inherit" else None)
    if "frame_index" in action:
        _require(all(action.get(key)==value for key,value in evidence.items()), "所选帧与已确认版本不符。")
    folder.mkdir(parents=True, exist_ok=True)
    file, receipt = folder/"frame.png", folder/"handoff.json"
    _require(folder.resolve()==folder and file.resolve()==file and receipt.resolve()==receipt, "接续目录异常。")
    proof = dict(action, **evidence)
    proof["mode"] = mode
    proof["requested"] = action["mode"]
    if receipt.exists():
        _require(json.loads(receipt.read_bytes()) == proof and file.is_file()
                 and digest(file)==proof["selected_sha256"], "衔接帧记录已变化，请先核对。")
    else:
        if not file.exists():
            with file.open("xb") as f:
                f.write(data)
        _require(digest(file)==proof["selected_sha256"], "已保存衔接图与本次选择不同。")
        write_json(receipt,proof)
    return file, proof


def _previous_track(plan, index, path, folder):
    from . import editing
    previous = plan["shots"][index-2]
    return editing._tracks(dict(plan, shots=[previous]), [path], [digest(path)], folder, "无声")[0]


def _source(ws, db, project, action, prior, previous_item, index):
    _require(previous_item["index"]==index-1 and ws.verified_asset_path(
        db,project,previous_item["video"],"前镜源片")==prior, "前镜镜序或来源已变化。")
    if not action.get("source_job"):
        return None
    row = db.execute("""SELECT payload FROM messages WHERE project=? AND kind='video'
                        AND json_extract(payload,'$.job')=?""", (project,action["source_job"])).fetchone()
    _require(row, "本次接续的来源工单已失效。")
    film = json.loads(row[0])
    _require(film["receipt"]["sha256"] == action["receipt_sha256"]
             and previous_item["video"]["id"] == action["previous_asset"]
             and film["shots"][index-1]["video"]["id"] == action["next_asset"], "本次接续的镜头来源已改变。")
    receipt = ws.verified_asset_path(db, project, film["receipt"], "剪辑回执")
    edit = json.loads(receipt.read_bytes())
    _require(edit["shots"] == film["cuts"], "来源剪辑回执有变化。")
    return edit["shots"][index-2]


async def bind(ws, project, job, plan, snapshot, output, index, shot, binding, previous, prior, previous_item, saved, reuse):
    """Called only after the preceding shot has finished. No generator or retry is launched here."""
    from .app import encode, check_instruction
    action = snapshot["handoff_actions"].get(str(index-1))
    if not action or reuse:
        return binding, previous, False
    check_instruction(action["hint"])
    with ws.db() as db:
        row = db.execute("SELECT owner FROM projects WHERE id=?", (project,)).fetchone()
        _require(row and row[0]==action["owner"] and project==action["project"]
                 and action["left"]==index-1 and action["right"]==index
                 and action.get("job")==snapshot.get("source_job"), "接续来源、用户或镜号不匹配。")
        ws.terms.require(row[0])
        track = _source(ws,db,project,action,prior,previous_item,index)
        mode = action["mode"]
        if mode == "auto":
            if not binding or action["selection"] or snapshot.get("video_model") not in ("auto","h3"):
                mode = "independent"
            else:
                initial = binding.get("planned",binding)
                mode, _ = _rule(*plan["shots"][index-2:index], ws.frame_asset_path(db,project,previous_item["first_frame"]),
                                ws.frame_asset_path(db,project,initial["image"]),False)
        if mode == "independent":
            return binding, None, True
        current = next((v for v in frames.versions(db,project) if v["shot"]==index and v["selected"]),None)
        if action["selection"] or action.get("source_job"):
            _require(_identity(current) == action["selection"] and (not current or action["replace"]),
                     "已选首帧发生变化，请重新确认。")
        elif current:
            _require(current.get("job")==job and current.get("origin")=="production_plan",
                     "本镜另有已确认首帧，请重新确认。")
    _require(not plan.get("horizontal_flip") and not shot.get("mirror_handedness"), "镜像构图需要重新核对接续。")
    folder=output/"opening-frames"/f"handoff-{index:02}"
    if track is None:
        track = await asyncio.to_thread(_previous_track, plan, index, prior, folder)
    pos=action.get("frame_index",track["out_frame_exclusive"]-1)
    source=dict(action, render_job=job, source_job=action.get("source_job",job),
                previous_asset=previous_item["video"]["id"])
    file, proof = await asyncio.to_thread(_stage,prior,track,mode,pos,folder,source)
    with ws.db() as db:
        ws.terms.require(action["owner"])
        if binding and binding.get("handoff"):
            _require(binding["handoff"]==proof and ws.frame_asset_path(db,project,binding["image"])==file,
                     "已保存的衔接图发生变化。")
        else:
            _require(not saved, "已完成镜头缺少接续依据，请先复核。")
            image = ws.register(db,project,file,"frame_image",file.name)
            binding = dict(kind="handoff",shot=index,image=image,cut_frame=mode=="continuous",handoff=proof,
                           planned=binding,version=0)
            snapshot.setdefault("selected_frames",{})[str(index)] = binding
            db.execute("UPDATE jobs SET snapshot=? WHERE project=? AND id=?", (encode(snapshot),project,job))
    shot["handoff_motion"] = action["hint"]
    if "duration_seconds" in action:
        shot["duration_seconds"] = plan["shots"][index-1]["duration_seconds"] = action["duration_seconds"]
    return binding, None, True


def record(snapshot,index,item,reuse):
    if reuse:
        return
    action = snapshot.get("handoff_actions",{}).get(str(index-1))
    if action:
        proof = snapshot.get("selected_frames",{}).get(str(index),{}).get("handoff")
        item["handoff"] = dict(proof,actual_sha256=item.get("model_first_frame",item["first_frame"])["sha256"]) if proof else dict(action,mode="independent")
    elif prior := snapshot.get("kept_handoffs", {}).get(str(index)):
        item["handoff"] = dict(prior, actual_sha256=item.get("model_first_frame",item["first_frame"])["sha256"])


def verify_edit(snapshot,edit,rendered):
    for action in (*snapshot.get("handoff_actions",{}).values(),
                   *snapshot.get("kept_handoffs",{}).values()):
        left=action["left"]
        proof=rendered[left].get("handoff")
        _require(proof, "接续镜头缺少输入记录。")
        if proof["mode"] in LINKED:
            t = edit["shots"][left-1]
            _require(all(t.get(k)==proof[k] for k in ("source_sha256","in_frame","out_frame_exclusive","fps"))
                     and (proof["mode"]!="continuous" or proof["frame_index"]==t["out_frame_exclusive"]-1),
                     "最终剪出点与接续帧不一致，已保留前镜，请重新核对。")
            proof["right_in"]=edit["shots"][left]["in_frame"]
