"""Read-only technical review of an existing local A6 session. No creator verdict."""
from contextlib import closing, contextmanager
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3

if __package__:
    from .a6_collect import ROOT_ID, files_for, project_asset, read, require, sha
else:
    from a6_collect import ROOT_ID, files_for, project_asset, read, require, sha


@contextmanager
def _workspace(home):
    try:
        database = (home / "workspace.sqlite3").resolve(strict=True)
        uri = database.as_uri() + "?mode=ro"
        wal = database.with_name(database.name + "-wal")
        # On Windows a read-only evidence volume cannot take SQLite WAL locks.
        # Never ignore pending WAL frames, even if opening a live workspace fails.
        def checkpointed():
            return not (wal.exists() and wal.stat().st_size) and not database.with_name(database.name + "-journal").exists()

        frozen = checkpointed()
        if frozen:
            original = database.stat().st_mtime_ns
            uri += "&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=4)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db
            if frozen:
                require(checkpointed() and original == database.stat().st_mtime_ns, "记录在核对中发生变化，请重试。")
    except (OSError, sqlite3.Error, KeyError, IndexError, TypeError, AttributeError,
            json.JSONDecodeError, UnicodeError, OverflowError, RecursionError) as exc:
        raise ValueError("工作区、工单、素材或下载文件无法核对。") from exc


def baseline(home: Path) -> list[str]:
    """Capture before creation. Never mistake an unreadable database for an empty one."""
    with _workspace(home) as db:
        return [row[0] for row in db.execute("SELECT id FROM projects ORDER BY id")]


def _time(value):
    try:
        dt = datetime.fromisoformat(value)
        require(dt.utcoffset() is not None, "记录时间缺少时区。")
        return dt
    except (ValueError, TypeError):
        raise ValueError("记录时间缺少时区或格式不正确。") from None


def _versions(db, event, selected):
    # dfa9 numbers all completed video messages, including single-shot previews.
    rows = db.execute("""
        SELECT m.id,m.created,m.payload,j.id AS job,j.snapshot,j.created AS submitted
        FROM messages m JOIN jobs j ON m.project=j.project AND json_extract(m.payload,'$.job')=j.id
        WHERE m.project=? AND m.id<? AND m.kind='video' AND j.state='complete' ORDER BY m.id
    """, (event["project"], event["id"]))
    first = revised = None
    for number, row in enumerate(rows, 1):
        snap = json.loads(row["snapshot"])
        if snap.get("mode") != "rough_cut":
            continue
        item = dict(row, number=number, payload=json.loads(row["payload"]))
        if first is None:
            require(not snap.get("source_job"), "首剪来源不完整。")
            first = item
        elif (snap.get("targeted_retake") is True and snap.get("source_job") == first["job"]
              and len(snap.get("pickup_indices", [])) == 1 and selected in (first["job"], item["job"])):
            revised = dict(item, changed=snap["pickup_indices"])
    require(revised, "导出版本必须是本项目首剪或其单镜定向重拍版。")
    require(ROOT_ID.fullmatch(first["job"]) and ROOT_ID.fullmatch(revised["job"])
            and first["job"] != revised["job"], "版本工单号不正确。")
    return first, revised


def _conversation(db, event, first, revised, started):
    project = event["project"]
    opening = db.execute("SELECT created FROM messages WHERE project=? ORDER BY id LIMIT 1",
                         (project,)).fetchone()
    require(started <= _time(opening[0]), "项目在本次记录之前已经开始。")
    previous_id, previous_at = 0, started
    for item in (first, revised, event):
        action = db.execute("""
            SELECT created FROM messages WHERE project=? AND role='user' AND id>? AND id<?
            AND kind IN ('text','control','confirmed') AND length(trim(text))>0 ORDER BY id LIMIT 1
        """, (project, previous_id, item["id"])).fetchone()
        require(action and previous_at <= _time(action[0]) <= _time(item["submitted"]) <= _time(item["created"]),
                "缺少按时间顺序的创意、定向修改或导出操作。")
        if item is first:
            first_user_at = action[0]
        previous_id, previous_at = item["id"], _time(item["created"])
    return first_user_at


_FLAGS = {"--offline", "--disable-api-nodes", "--lowvram", "--novram", "--normalvram",
          "--highvram", "--disable-pinned-memory", "--fast-disk", "--fp16-vae", "--cache-none"}


def _weights(folder, workflow):
    """Read only the local video graph. Never include prompts, paths, or arbitrary node inputs."""
    if workflow != "video-workflow.json":
        return None
    try:
        path = (folder / workflow).resolve(strict=True)
        if path.parent != folder or path.stat().st_size > 4 * 1024 * 1024:
            return None
        graph = read(path)
        weights = set()
        for node in graph.values():
            if not node.get("class_type", "").endswith("Loader"):
                continue
            for key, value in node["inputs"].items():
                if key in {"unet_name", "clip_name", "vae_name", "ckpt_name", "lora_name"} and isinstance(value, str):
                    name = Path(value).name
                    if re.fullmatch(r"[A-Za-z0-9_.+-]+\.(safetensors|gguf|ckpt)", name):
                        weights.add(name)
        return sorted(weights) or None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return None


def _production(path):
    receipt = read(path)
    runtime = receipt.get("runtime")
    runtime = runtime if isinstance(runtime, dict) else {}
    argv = runtime.get("argv")
    video = receipt["video"]

    def label(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9. +_-]{1,96}", value) else None

    def stream(spec):
        if not isinstance(spec, dict):
            return None
        rate = spec.get("avg_frame_rate")
        data = {k: spec.get(k) if type(spec.get(k)) is int else None for k in ("width", "height")}
        data["avg_frame_rate"] = rate if isinstance(rate, str) and re.fullmatch(r"\d+/\d+", rate) else None
        return data

    return {
        "runtime": {**{k: label(runtime.get(k)) for k in ("backend", "comfyui", "pytorch")},
                    "flags": sorted(_FLAGS.intersection(a for a in argv if isinstance(a, str)))
                    if isinstance(argv, list) else None},
        "video": {"model": label(video.get("model")), "stream": stream(video.get("stream")),
                  "native_stream": stream(video.get("native_stream")),
                  "weights": _weights(path.parent, video.get("workflow"))},
    }


def _segmented_jobs(folder, receipt):
    """dfa9 Wan may reuse the first beat. video.jobs only lists newly submitted jobs."""
    require(receipt["video_backend"] == "wan", "分段工单后端不一致。")
    ids, submitted = [], []
    for stage in ("motion-01", "motion-02"):
        part = receipt["motion_parts"][stage]
        reused = stage == "motion-01" and bool(part.get("reused_prompt_id"))
        name = "reused-motion-01.json" if reused else stage + "-job.json"
        video = (folder / (stage + ".mp4")).resolve(strict=True)
        job_file = (folder / name).resolve(strict=True)
        require(video.parent == job_file.parent == folder and part["job"] == name
                and part["file"] == video.name and sha(video) == part["sha256"], "分段源片或工单不匹配。")
        job = read(job_file)
        require(job["state"] == "complete", "分段视频工单尚未完成。")
        ids.append(job["prompt_id"])
        if reused:
            require(part["reused_prompt_id"] == ids[0], "沿用的第一段工单不匹配。")
        else:
            submitted.append(name)
    require(receipt["video"]["jobs"] == submitted and ids[0] != ids[1], "分段视频工单列表不匹配。")
    return ids


def _shots(db, home, project, first, revised):
    _, old = files_for(db, home, project, first, segmented_jobs=_segmented_jobs)
    _, new = files_for(db, home, project, revised, segmented_jobs=_segmented_jobs)
    target = revised["changed"][0]
    require(len(old) == len(new) > 1 and type(target) is int and 1 <= target <= len(old),
            "需要多镜首剪和有效的单镜修改。")
    for i, (before, after) in enumerate(zip(old, new), 1):
        require(before["index"] == after["index"] == i, "镜头次序与分镜不一致。")
        if i == target:
            require(before["source_sha256"] != after["source_sha256"] and before["job"] != after["job"],
                    "指定镜头未取得新的源片和工单。")
        else:
            require(before == after, "其他镜头的源片、工单或剪辑已改变。")
    for item, shots in ((first, old), (revised, new)):
        for shot, source in zip(shots, item["payload"]["shots"], strict=True):
            # Sound edit details may include private narration. Only compare them in memory.
            del shot["edit"]
            ids = shot["job"] if isinstance(shot["job"], list) else [shot["job"]]
            require(shot["model"] in ("h3", "wan") and ids and all(re.fullmatch(r"[a-f0-9-]{32,36}", x) for x in ids)
                    and re.fullmatch(r"[a-f0-9]{64}", shot["input_sha256"]), "镜头后端或输入工单不完整。")
            shot.update(_production(project_asset(db, home, project, source["receipt"], "receipt")))
        item["shots"] = shots


def _exports(db, home, project, picked, exported, downloaded):
    frame = picked["payload"]
    require(all(frame[key] == exported[key] for key in ("video", "cover", "title_file", "receipt", "shots")),
            "导出素材与指定版本不一致。")
    receipt = read(project_asset(db, home, project, frame["receipt"], "receipt"))
    files = {}
    for kind, key, filename in (("video", "video", "rough-cut.mp4"), ("cover", "cover", "cover.jpg"),
                                ("title_file", "title", "title.txt")):
        ref = frame[kind]
        path = project_asset(db, home, project, ref, kind)
        require(ref["sha256"] == receipt["exports"][key]["sha256"] and path.stat().st_size > 0,
                "成片、封面或标题与剪辑回执不符。")
        if kind == "video":
            require(not downloaded.samefile(path), "请选择独立保存的 MP4，不能使用项目源文件或硬链接。")
        files[filename] = {"bytes": path.stat().st_size, "sha256": ref["sha256"]}
    return files


def review(home: Path, prior: list[str], downloaded: Path, started_at: str) -> dict:
    """Match a separate saved MP4 to a new project's actual export and parent/child jobs."""
    with _workspace(home) as db:
        started = _time(started_at)
        downloaded = downloaded.resolve(strict=True)
        require(downloaded.is_file() and downloaded.suffix.lower() == ".mp4"
                and not downloaded.is_relative_to((home / "projects").resolve()), "请选择项目外保存的 MP4。")
        digest = sha(downloaded)
        events = db.execute("""
            SELECT m.id,m.project,m.created,m.created AS submitted,m.payload
            FROM messages m JOIN projects p ON m.project=p.id
            WHERE m.kind='export' AND json_extract(m.payload,'$.video.sha256')=? ORDER BY m.id DESC
        """, (digest,))
        event = next((e for e in events if e["project"] not in prior and _time(e["created"]) >= started), None)
        require(event and ROOT_ID.fullmatch(event["project"]), "本次新项目中没有与下载 MP4 匹配的导出。")
        project = event["project"]
        stat = downloaded.stat()
        require(max(stat.st_mtime, getattr(stat, "st_birthtime", 0)) >= _time(event["created"]).timestamp(),
                "下载文件早于对应的导出记录。")
        exported = json.loads(event["payload"])
        first, revised = _versions(db, event, exported["job"])
        first_user_at = _conversation(db, event, first, revised, started)
        _shots(db, home, project, first, revised)
        picked = first if exported["job"] == first["job"] else revised
        files = _exports(db, home, project, picked, exported, downloaded)

        def summary(item):
            return dict(job=item["job"], number=item["number"], at=item["created"], shots=item["shots"])

        return {
            "project": project, "started_at": started_at, "first_user_at": first_user_at,
            "first": summary(first), "retake": dict(summary(revised), changed=revised["changed"]),
            "export": dict(job=picked["job"], number=picked["number"], at=event["created"], files=files),
            "downloaded": {"sha256": digest, "bytes": stat.st_size},
            "backends": sorted({s["model"] for item in (first, revised) for s in item["shots"]}),
            "technical_checks_passed": True,
        }
