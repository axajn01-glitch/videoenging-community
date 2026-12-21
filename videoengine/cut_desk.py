"""Review the adopted cut and save a separate, reversible edit with no inference."""

import asyncio
import base64
import binascii
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

from . import editing, publishing, rolling_cut, slip_cut, edit_clock
from .recovery import write_json


_AUDIO_BYTES = 14 * 1024**2
_WINDOW = ("kind", "shot", "source", "source_sha256")
_FIELDS = {"inspect": _WINDOW, "visual": ("left_roi", "right_roi"), "beats": ("music",),
           "render": _WINDOW + ("offset", "music", "gain", "proof")}


def _validate(data):
    if isinstance(data, dict) and data.get("action") == "diagnose":
        if (set(data) != {"job", "shot", "token", "action"} or type(data["shot"]) is not int
                or data["shot"] < 1 or not isinstance(data["job"], str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]+", data["job"]) or not isinstance(data["token"], str)):
            raise web.HTTPBadRequest(text="请从分镜修改中选择要核查的镜头。")
        return
    common = {"job", "token", "left", "right", "action"}
    if (not isinstance(data, dict) or not isinstance(data.get("action"), str)
            or data["action"] not in _FIELDS or not common <= data.keys()
            or data.keys() - common - set(_FIELDS[data["action"]])
            or not isinstance(data["job"], str) or not isinstance(data["token"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", data["job"])):
        raise web.HTTPBadRequest(text="请选择已采用版的相邻两镜。")
    if (set(_WINDOW) | {"proof"}) & data.keys():
        kind = data.get("kind")
        expected = common | {"kind", "shot"}
        if kind == "assembly":
            expected.update(("source", "source_sha256"))
            if (not isinstance(data.get("source"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", data["source"])
                    or data["source"] == data["job"] or not isinstance(data.get("source_sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", data["source_sha256"])):
                raise web.HTTPBadRequest(text="请指定同项目的另一版成片。")
        if data["action"] == "render":
            expected.update(("offset", "proof"))
            if (type(data.get("offset")) is not int or (kind == "assembly") != (data["offset"] == 0)
                    or not isinstance(data.get("proof"), str) or not re.fullmatch("[0-9a-f]{64}", data["proof"])):
                raise web.HTTPBadRequest(text="请先预览本镜的取用范围。")
        if (kind not in ("slip", "assembly") or data.keys() != expected
                or type(data["shot"]) is not int or data["shot"] not in (data["left"], data["right"])):
            raise web.HTTPBadRequest(text="试剪必须绑定当前版本的一个镜头。")
        return
    if data["action"] == "render":
        gain = data.get("gain", .35)
        if (type(data.get("offset")) is not int or type(gain) not in (int, float)
                or not 0 <= gain <= 1 or (not data["offset"] and (not data.get("music") or not gain))):
            raise web.HTTPBadRequest(text="请先调整切点或添加有音量的配乐。")
    if data.get("music") is not None or data["action"] == "beats":
        raw = data.get("music")
        if not isinstance(raw, str) or not 0 < len(raw) <= 4 * ((_AUDIO_BYTES + 2) // 3):
            raise web.HTTPBadRequest(text="请使用不超过 14 MiB 的本地配乐。")
    if data["action"] == "visual":
        boxes = [data.get(name + "_roi") for name in ("left", "right")]
        if boxes != [None, None]:
            for box in boxes:
                if (not isinstance(box, list) or len(box) != 4
                        or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box)
                        or min(box[2:]) <= 0 or box[0]+box[2] > 1.000001 or box[1]+box[3] > 1.000001):
                    raise web.HTTPBadRequest(text="请在两个画面中分别圈出同一个区域。")


def _decode_audio(raw, folder, seconds):
    # No caller-controlled URLs, paths or playlists. Only the decoded PCM reaches the mixer.
    from pathlib import Path
    if not math.isfinite(seconds) or not 0 < seconds <= 600:
        raise ValueError("当前配乐只支持 10 分钟内的成片。")
    try:
        samples = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("配乐数据无效。") from exc
    if not 0 < len(samples) <= _AUDIO_BYTES:
        raise ValueError("请使用不超过 14 MiB 的音频。")
    path = Path(folder) / "soundtrack.wav"
    source = path.with_suffix(".input")
    source.write_bytes(samples)
    try:
        editing._ffmpeg("-protocol_whitelist", "file", "-format_whitelist",
                        "wav,mp3,flac,ogg,mov,mp4,m4a,3gp,3g2,mj2", "-i", str(source),
                        "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1",
                        "-t", str(seconds), "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(path))
    except (RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("无法读取配乐，请换用有音轨的 WAV、MP3、FLAC、Ogg 或 M4A 文件。") from exc
    if path.stat().st_size <= 128:
        raise ValueError("配乐没有可读采样。")
    return path


def _read(ws, db, pid, asset, kind):
    if not isinstance(asset, dict) or not re.fullmatch(r"[a-zA-Z0-9_-]+", str(asset.get("id", ""))):
        raise ValueError("本版缺少必要的登记素材。")
    if not db.execute("SELECT 1 FROM assets WHERE project=? AND id=? AND kind=?",
                      (pid, asset["id"], kind)).fetchone():
        raise ValueError("本版素材登记不匹配。")
    return ws.verified_asset_path(db, pid, asset, "剪辑素材")


def _donor(db, pid, data):
    """Resolve a second plan from this project only. Never accept a caller-provided path."""
    from .app import check_export_source, film_versions
    source = data["source"]
    version = next((v for v in film_versions(db, pid) if v["job"] == source), None)
    if (not version or version["mode"] != "rough_cut" or version["active"]
            or version["video_sha256"] != data["source_sha256"]):
        raise ValueError("来源版已变化，或不属于本项目的可用粗剪。")
    check_export_source(db, pid, source)
    return version, *_source_records(db, pid, source)


def _source_records(db, pid, source):
    rows = db.execute("""SELECT j.snapshot, j.plan, m.payload
         FROM jobs j JOIN messages m ON m.project=j.project AND m.kind='video'
              AND json_extract(m.payload,'$.job')=j.id
         WHERE j.project=? AND j.id=? AND j.state='complete'""", (pid, source)).fetchall()
    if len(rows) != 1:
        raise ValueError("无法唯一定位来源版。")
    snap, plan, film = (json.loads(raw) for raw in rows[0])
    if (not isinstance(plan, dict) or not isinstance(plan.get("shots"), list)
            or not isinstance(snap.get("shots"), list) or not isinstance(film.get("shots"), list)
            or len(plan["shots"]) != len(film["shots"]) or len(snap["shots"]) != len(film["shots"])
            or any(not isinstance(t, dict) or type(t.get("index")) is not int or t["index"] != i
                   or t.get("job", source) != source for i, t in enumerate(film["shots"], 1))):
        raise ValueError("来源版本的分镜顺序或制作记录不完整。")
    return snap, plan, film


def verify_revision_source(ws, db, pid, snapshot):
    """Reject stale media before inserting a job. Workers still recheck at point of use."""
    try:
        source = snapshot["source_job"]
        _, _, film = _source_records(db, pid, source)
        folder = publishing.project_path(ws.home, pid, "productions/" + source)
        movie = _read(ws, db, pid, film["video"], "video")
        receipt = _read(ws, db, pid, film["receipt"], "receipt")
        edit = json.loads(receipt.read_bytes())
        tracks = edit["shots"]
        if (movie.parent != folder or receipt != folder / editing.FILES["receipt"]
                or snapshot["source_production"]["video_sha256"] != film["video"]["sha256"]
                or not tracks or tracks != film["cuts"] or len(tracks) != len(snapshot["shots"])):
            raise ValueError("原版剪辑与回执不一致。")
        # Some earlier cuts lack export details or a per-shot source digest.
        # Whenever those fields exist, both the bytes and the references must agree.
        if "exports" in edit and edit["exports"]["video"]["sha256"] != film["video"]["sha256"]:
            raise ValueError("原版成片与回执不一致。")
        for i, (item, track) in enumerate(zip(film["shots"], tracks, strict=True), 1):
            path = _read(ws, db, pid, item["video"], "video")
            if (track.get("shot", i) != i or track.get("source_sha256", item["video"]["sha256"]) != item["video"]["sha256"]
                    or ("source" in track and Path(track["source"]) != Path(os.path.relpath(path, folder)))):
                raise ValueError("源片与剪辑记录不一致。")
            _read(ws, db, pid, item["first_frame"], "first_frame")
            for key in ("reference", "receipt", "model_first_frame"):
                if key in item:
                    _read(ws, db, pid, item[key], key)
            if track.get("prop_match"):
                rolling_cut._sidecar(folder, track["prop_match"]["output"], f"prop-matched-{i:02}.mp4")
        for i in snapshot["pickup_indices"]:
            binding = (snapshot.get("selected_frames") or {}).get(str(i))
            # A new handoff supplies a fresh opening; existing selections
            # on a normal retake remain pinned to this shot and asset.
            if binding and str(i-1) not in snapshot.get("handoff_actions", {}):
                if binding.get("shot", i) != i:
                    raise ValueError("采用首帧的镜号与重拍镜号不符。")
                if binding.get("kind") or "image" in binding:
                    ws.frame_asset_path(db, pid, binding["image"])
        if reference := snapshot.get("reference_id"):
            row = db.execute("SELECT sha256 FROM assets WHERE project=? AND id=?", (pid, reference)).fetchone()
            if not row:
                raise ValueError("参考图没有登记。")
            ws.verified_asset_path(db, pid, {"id": reference, "sha256": row[0]}, "参考图")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as exc:
        raise web.HTTPConflict(text="来源版的成片、回执、源片或参考图已变化，未开始制作。请核对原件。") from exc


def _proof(data, film, donor):
    # A later request must resolve exactly the same shot and version the creator previewed.
    return hashlib.sha256(json.dumps([data["token"], data["kind"], data["shot"], film["receipt"],
                                      donor], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _window(ws, pid, film, data, out, edit, original, paths):
    idx = data["shot"] - 1
    from .app import film_versions
    with ws.db() as db:
        active = next((v for v in film_versions(db, pid) if v["job"] == film["job"] and v["active"]), None)
        if active is None:
            raise ValueError("采用版已更换，请重新打开试剪。")
        donor = _donor(db, pid, data) if data["kind"] == "assembly" else None
        version, chosen = (donor[0], donor[3]) if donor else (active, film)
        donor_edit = None
        if donor:
            base = publishing.project_path(ws.home, pid, "productions/" + data["source"])
            receipt = _read(ws, db, pid, chosen["receipt"], "receipt")
            video = _read(ws, db, pid, chosen["video"], "video")
            donor_edit = json.loads(receipt.read_bytes())
            if (receipt != base / editing.FILES["receipt"] or video != base / editing.FILES["video"]
                    or donor_edit["exports"]["video"]["sha256"] != data["source_sha256"]
                    or donor_edit["shots"] != chosen.get("cuts") or len(chosen["shots"]) != len(edit["shots"])):
                raise ValueError("来源版的剪辑记录与成片不符。")
            paths[idx] = _read(ws, db, pid, chosen["shots"][idx]["video"], "video")
        frame = slip_cut.selection(edit, idx+1, donor_edit)
        track = (donor_edit or edit)["shots"][idx]
        clip = chosen["shots"][idx]["video"]
        if track["source_sha256"] != clip["sha256"]:
            raise ValueError("选中的源片与剪辑回执不同。")
        proof = _proof(data, film, donor)
    if out is None:
        rolling_cut._probe(paths[idx], track, track["source_frames"])
        url = f"/api/projects/{pid}/assets/"
        return dict(frame, kind=data["kind"], proof=proof, film_url=url+film["video"]["id"],
                    source_url=url+(chosen["video"]["id"] if track.get("frame_map") and donor else clip["id"]),
                    mapped=bool(track.get("frame_map")),source_version=version["number"], count=len(edit["shots"]),
                    has_mix=bool(edit.get("music_mix")), sound=edit["sound_mode"],
                    other_mix=bool(donor_edit and donor_edit.get("music_mix")))
    if data["proof"] != proof:
        raise ValueError("试排来源或计划已改变，请重新预览。")
    origins = []
    for i, t in enumerate(edit["shots"]):
        v, f, c = (version, chosen, track) if i == idx else (active, film, t)
        origins.append(dict(shot=i+1, job=v["job"], version=v["number"], video_sha256=v["video_sha256"],
                            receipt_sha256=f["receipt"]["sha256"], source_sha256=c["source_sha256"],
                            source_range=[c["in_frame"], c["out_frame_exclusive"]]))
    window = dict(shot=idx+1, donor=donor_edit, offset=data["offset"], sources=origins)
    names = rolling_cut.render(edit, list(paths.values()), out, pair=data["left"]-1, offset=0,
                               original=original, window=window)
    # A donor may disappear or change during encoding without a project edit.
    # Do not register a new candidate with an already broken provenance link.
    if donor:
        with ws.db() as db:
            for asset, kind in ((chosen["receipt"], "receipt"), (chosen["video"], "video"), (clip, "video")):
                _read(ws, db, pid, asset, kind)
    return json.loads((out / names["receipt"]).read_bytes())


def _diagnosis(edit, plan, index, source):
    """Only positive, located events count as evidence. Silence isn't a missing action."""
    from .action_events import observe
    t = edit["shots"][index-1]
    order = edit_clock.selected(t)
    result = dict(shot=index, source_sha256=t["source_sha256"], frames=len(order),
                  source_frames=t["source_frames"], first=order[0], last=order[-1],
                  finding="unknown", slip=False, trims=[])
    if t.get("prop_match"):
        return result
    if len(edit["shots"]) > 1:
        bounds = slip_cut.limits(edit, index)
        result["slip"] = bounds["minimum"] < 0 or bounds["maximum"] > 0
        for left in (index-1, index):
            if 0 < left < len(edit["shots"]):
                limits = rolling_cut.limits(edit, left-1)
                if limits["minimum"] < 0 or limits["maximum"] > 0:
                    result["trims"].append(left)
    shot = plan["shots"][index-1]
    if shot.get("retake_from_action"):
        shot = dict(shot, end_state="")
    event = observe(source, shot, float(rolling_cut._rate(t)), t["source_frames"],
                    plan.get("references", {}).get("prop", ""))
    if event:
        start, stop = event["start_frame"], event["end_frame"]
        contact = event.get("contact_frame")
        if not 0 <= start <= stop < t["source_frames"]:
            return result
        result.update(start=start, end=stop, contact=contact, kind=event["kind"])
        if stop >= t.get("terminal_blend", {}).get("first_excluded_frame", t["source_frames"]):
            result["finding"] = "excluded"
        elif start < order[0] or stop > order[-1] or (contact is not None and contact not in order):
            result["finding"] = "outside"
        else:
            result["finding"] = "inside"
    return result


def _prepare(ws, pid, film, data, out):
    pair = data.get("left", 1) - 1
    cmd = data["action"]
    with ws.db() as db:
        original = _read(ws, db, pid, film["video"], "video")
        receipt = _read(ws, db, pid, film["receipt"], "receipt")
        expected = publishing.project_path(ws.home, pid, "productions/" + data["job"])
        if original.parent != expected or receipt != expected / editing.FILES["receipt"]:
            raise ValueError("无法核实这一版的剪辑目录。")
        edit = json.loads(receipt.read_text(encoding="utf-8"))
        tracks = edit["shots"]
        if (edit["exports"]["video"]["sha256"] != film["video"]["sha256"]
                or tracks != film.get("cuts") or len(tracks) != len(film["shots"])):
            raise ValueError("原版剪辑与回执不一致。")
        if cmd == "diagnose":
            i = data["shot"] - 1
            item = film["shots"][i]
            if (item["index"] != i+1 or item.get("job", film["job"]) != film["job"]
                    or tracks[i]["shot"] != i+1 or item["video"]["sha256"] != tracks[i]["source_sha256"]):
                raise ValueError("本镜的登记源片与剪辑记录不一致。")
            path = _read(ws, db, pid, item["video"], "video")
            row = db.execute("SELECT plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                             (pid, film["job"])).fetchone()
            if not row or not row[0]:
                raise ValueError("本镜没有完整的制作记录。")
            result = _diagnosis(edit, json.loads(row[0]), i+1, path)
            _read(ws, db, pid, item["video"], "video")
            return result
        limits = rolling_cut.limits(edit, pair)
        paths = {}
        if cmd in ("inspect", "render"):
            for i in range(len(tracks)) if cmd == "render" else (pair, pair + 1):
                asset = film["shots"][i]["video"]
                paths[i] = _read(ws, db, pid, asset, "video")
                if tracks[i]["source_sha256"] != asset["sha256"] or tracks[i]["shot"] != i + 1:
                    raise ValueError("源片与剪辑记录不一致。")
    if data.get("kind"):
        return _window(ws, pid, film, data, out, edit, original, paths)
    a, b = tracks[pair:pair+2]
    cut = limits["cut_frame"]
    if cmd == "visual":
        # Read the *finished* pixels. This respects flips, prop corrections and all previous edits.
        from .visual_match import compare
        return compare(original, original, left_frame=cut-1, right_frame=cut,
                       left_start=cut-edit_clock.length(a),
                       right_stop=cut+edit_clock.length(b),
                       left_roi=data.get("left_roi"), right_roi=data.get("right_roi"))
    if cmd == "inspect":
        url = f"/api/projects/{pid}/assets/"
        result = dict(limits, film_url=url+film["video"]["id"], has_mix=bool(edit.get("music_mix")))
        for i, side in [(pair, "left"), (pair+1, "right")]:
            t = tracks[i]
            if t.get("prop_match"):
                # The corrected movie is not in the public asset table. Do not show the uncorrected cut.
                raise ValueError("该镜使用了道具校正，暂仅支持成片画面检查。")
            result[side+"_url"] = url + film["shots"][i]["video"]["id"]
            result[side+"_duration"] = edit_clock.length(t)
            result[side+"_in"] = t["in_frame"]
            result[side+"_out"] = t["out_frame_exclusive"]
            result[side+"_flip"] = bool(t.get("horizontal_flip", edit.get("horizontal_flip")))
        return result
    if data.get("music") is not None and edit.get("music_mix"):
        raise ValueError("这版已经混入配乐。请从配乐前的版本重新选择。")
    if cmd == "render":
        if a.get("prop_match") or b.get("prop_match"):
            raise ValueError("道具校正镜头暂不支持试剪。")
        if not limits["minimum"] <= data["offset"] <= limits["maximum"]:
            raise ValueError("切点超出两镜实际余帧范围。")
    with TemporaryDirectory(dir=ws.home, prefix=".cut-audio-") as temp:
        music = (_decode_audio(data["music"], temp, limits["seconds"])
                 if data.get("music") is not None else None)
        if cmd == "beats":
            from .beat_grid import analyze, suggest
            result = analyze(music, seconds=limits["seconds"])
            result["suggestion"] = suggest(result, cut_frame=cut, fps=limits["fps"],
                                           minimum=limits["minimum"], maximum=limits["maximum"])
            return result
        names = rolling_cut.render(edit, list(paths.values()), out, pair=pair, offset=data["offset"],
                                   original=original, music=music, gain=data.get("gain", .35))
    return json.loads((out / names["receipt"]).read_text(encoding="utf-8"))


def _save(ws, db, project, film, data, job, out, result):
    from .app import encode, insert_job, note, production_context, stamp
    from . import handoff
    pid, parent = project["id"], data["job"]
    previous = next(v for v in project["versions"] if v["job"] == parent and v["active"])
    row = db.execute("SELECT snapshot,plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                     (pid, parent)).fetchone()
    snap, plan = json.loads(row["snapshot"]), json.loads(row["plan"])
    if len(plan["shots"]) != len(result["shots"]):
        raise ValueError("分镜与成片不匹配。")
    shots = [dict(s, job=job, source_job=parent) for s in film["shots"]]
    changed = result["revision"]["changed_indices"]
    if data.get("kind"):
        n = data["shot"]
        donor = _donor(db, pid, data) if data["kind"] == "assembly" else None
        if _proof(data, film, donor) != data["proof"]:
            raise ValueError("试排来源已变化，请重新预览。")
        if donor:
            version, other, other_plan, selected = donor
            shots[n-1] = dict(selected["shots"][n-1], job=job, source_job=version["job"])
            plan["shots"][n-1] = other_plan["shots"][n-1]
            snap["shots"][n-1] = other["shots"][n-1]
            binding = (other.get("selected_frames") or {}).get(str(n))
            if binding:
                snap.setdefault("selected_frames", {})[str(n)] = binding
            elif snap.get("selected_frames"):
                snap["selected_frames"].pop(str(n), None)
            change = f"第 {n} 镜取自第 {version['number']} 版"
        else:
            change = f"第 {n} 镜保时长滑移 {data['offset']:+d} 帧"
        change += f"，切点与原声保留第 {previous['number']} 版，请复核接续"
    else:
        change = f"第 {data['left']}、{data['right']} 镜切点 {data['offset']:+d} 帧"
    if data.get("music"):
        change += "，加入配乐"
    origin = dict(job=parent, film_version=previous["number"], production=previous.get("production"),
                  video_sha256=previous["video_sha256"])
    for key in ("targeted_retake", "replaced_opening"):
        snap.pop(key, None)
    handoff.derive(snap)
    snap.update(source_job=parent, pickup_indices=changed if data.get("kind") else [], source_production=origin,
                pickup_note=change, rolling_cut=result["rolling_cut"], music_mix=bool(result.get("music_mix")))
    for shot, track in zip(plan["shots"], result["shots"]):
        shot["duration_seconds"] = track["duration_seconds"]
    insert_job(db, pid, job, snap)
    db.execute("UPDATE jobs SET plan=?,state='complete' WHERE project=? AND id=?", (encode(plan), pid, job))
    write_json(out / "plan.json", plan)
    keys = {"video":"video", "cover":"cover", "title_file":"title", "receipt":"receipt"}
    assets = ws.media_assets(db, pid, out, {key:editing.FILES[role] for key, role in keys.items()})
    if any(assets[key]["sha256"] != result["exports"][role]["sha256"]
           for key, role in keys.items() if key != "receipt"):
        raise ValueError("生成的候选文件未通过校验。")
    number = len(project["versions"]) + 1
    production = dict(production_context(db, pid), job=job, film_version=number)
    write_json(out / "release-receipt.json", dict(
        production=production, submitted_with=snap["submitted_with"], source_production=origin,
        changed_shots=changed, rolling_cut=result["rolling_cut"],
        sha256={key:asset["sha256"] for key, asset in assets.items()}))
    # Keep the source IDs for future retakes. Metadata about the parent belongs to the parent.
    payload = {key:film[key] for key in ("title", "first_frame", "reference") if key in film}
    if data.get("kind") == "assembly" and data["shot"] == 1:
        for key in ("first_frame", "reference"):
            payload.pop(key, None)
            if key in shots[0]:
                payload[key] = shots[0][key]
    payload.update(assets, job=job, shots=shots,
                   cuts=result["shots"], candidate=True, rolling_cut=result["rolling_cut"],
                   music_mix=bool(result.get("music_mix")), source_production=origin, production=production)
    message = f"已保存第 {number} 版试剪候选。{change}。当前采用版未变。"
    note(db, pid, "assistant", message, "video", payload)
    db.execute("UPDATE projects SET updated=? WHERE id=?", (stamp(), pid))
    return dict(job=job, number=number, message=message, video=assets["video"])


async def _run(ws, request, data):
    from .app import check_export_source, uid
    if data["action"] == "diagnose":
        with ws.db() as db:
            project = ws.project(request, db)
            pid = project["id"]
            version, _ = ws.director_source(db, project, data)
            rows = db.execute("""SELECT payload FROM messages WHERE project=? AND kind='video'
                                 AND json_extract(payload,'$.job')=?""", (pid, version["job"])).fetchall()
            if len(rows) != 1:
                raise web.HTTPConflict(text="无法唯一确认这版影片。")
            film = json.loads(rows[0][0])
        result = await asyncio.to_thread(_prepare, ws, pid, film, data, None)
        with ws.db() as db:
            ws.director_source(db, ws.project(request, db), data)
        return dict(result, job=version["job"], token=data["token"])
    save = data["action"] == "render"
    with ws.db() as db:
        project, _, _, film = ws.continuity_target(db, request, data)
        pid = project["id"]
        if not film:
            raise web.HTTPConflict(text="请先选择有真实剪辑记录的影片。")
        if save:
            check_export_source(db, pid, data["job"])
    out = None
    committed = False
    try:
        if save:
            job = uid()
            path = publishing.project_path(ws.home, pid, "productions/" + job)
            path.mkdir(exist_ok=False)
            out = path
        result = await asyncio.to_thread(_prepare, ws, pid, film, data, out)
        with ws.db() as db:
            # Never attach a slow response to a changed selection, project, owner or review.
            current, _, _, target = ws.continuity_target(db, request, data)
            if save:
                result = _save(ws, db, current, target, data, job, out, result)
        committed = True
        if save:
            if await asyncio.to_thread(ws.checkpoint, "试剪候选完成", job) is None:
                result["message"] += "恢复点未创建，请在工作区恢复中重试。"
        return result
    finally:
        if out is not None and not committed:
            # Only the fresh, exclusively created UUID directory belongs to this failed operation.
            shutil.rmtree(out, ignore_errors=True)


async def handle(ws, request):
    if request.content_type != "application/json" or request.query_string:
        raise web.HTTPBadRequest(text="请从分镜画布操作。")
    try:
        data = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise web.HTTPBadRequest(text="试剪参数格式不正确。") from exc
    _validate(data)
    # Switching tabs can abort a browser read before its decoder exits.
    # Only another diagnosis may wait for that reader, never for a render.
    if data["action"] == "diagnose":
        with ws.db() as db:
            ws.director_source(db, ws.project(request, db), data)
        while ws._cut_reader is not None and ws._cut_reader.get_name() == "shot-diagnosis":
            await asyncio.wait((ws._cut_reader,))
            await asyncio.sleep(0)
    if ws.tasks or ws.gpu.locked() or ws._cut_reader is not None:
        raise web.HTTPConflict(text="本机仍在处理其他任务，请稍后重试。")

    async def bounded():
        async with ws.gpu:
            return await _run(ws, request, data)

    task = ws._cut_reader = asyncio.create_task(bounded())
    if data["action"] == "diagnose":
        task.set_name("shot-diagnosis")
    ws.tasks.add(task)

    def done(t):
        ws._cut_reader = None
        ws.tasks.discard(t)
        if not t.cancelled():
            t.exception()

    task.add_done_callback(done)
    try:
        result = await asyncio.shield(task)
        return web.json_response(result, headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})
    except web.HTTPException:
        raise
    except (ValueError, TypeError, IndexError, KeyError, RuntimeError, OSError,
            ArithmeticError, subprocess.SubprocessError) as exc:
        text = str(exc) if type(exc) is ValueError and str(exc)[:1] and '\u4e00' <= str(exc)[0] <= '\u9fff' else ""
        raise web.HTTPUnprocessableEntity(text=text or "素材或剪辑区间无法核实，请检查原片、回执及磁盘。") from exc
