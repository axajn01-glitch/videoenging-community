"""Local chat workspace. Run with python -m videoengine.app."""

import argparse
import asyncio
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import uuid
import webbrowser

from aiohttp import web
from PIL import Image, UnidentifiedImageError

from . import compat07, frames, memory, publishing, safety, storyboard_frames, terms
from .recovery import (
    DB,
    MARK,
    MigrationRequired,
    Recovery,
    RecoveryError,
    check_format,
    connect,
    digest,
    set_identity,
    write_json,
)
from . import recovery_web
from .release_context import ReleaseSession


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "web"
DEFAULT_HOME = ROOT / ".videoengine"
BUSY = {"discussing", "queued", "planning", "rendering"}
CONFIRM = re.compile(
    r"(?:(?:好[的啊]?|可以)[，,、\s]*)?(?:按这[个版样](?:方案)?(?:来)?拍|按这个方案(?:来)?拍|开始(?:拍摄|制作|生成|拍)|确认(?:制作|开拍|生成|拍摄)?|就这样拍|开拍)(?:吧)?[。！!\s]*"
)
RETRY = {"重试", "再试一次", "重新制作", "重新生成", "继续制作"}
REPEAT_PREVIEW = {"按原方案再拍一版", "按原方案重新生成预览"}
FILM_VIDEO_MODEL = re.compile(
    r"(?:本片|这(?:部|条)(?:影片|短片|片子)|全片|(?:本片的?)?(?:全部|所有)镜头)"
    r"(?:的?(?:全部|所有)镜头)?\s*(?:都|统一)?\s*(?:使用|采用|改用|用)\s*"
    r"(MiniMax\s*[- ]?H3|H3|Wan(?:\s*2\.2(?:[-\s]*TI2V[-\s]*5B)?)?|自动(?:选型|选择)?)"
    r"(?![A-Za-z0-9])", re.I,
)
PICKUP = re.compile(r"(?:请)?按原分镜补拍([第镜头、，,和及\s\d一二两三四五六七八九十]+)(?:[。；;：:]\s*(.{0,1800}))?[！!\s]*", re.S)
NUMBER = r"(?:[0-9]{1,6}|[一二两三四五六七八九十]{1,4})"
RETAKE = re.compile(rf"(?:请|帮我)?只(?:修改|重拍|改动|改|拍)\s*第?\s*({NUMBER})\s*(?:个)?镜(?:头)?[。.!！：:，,、；;\s]*(.*)", re.S)
RECUT = re.compile(r"(?:请)?按原素材重剪(?:[。；;：:]\s*(.*))?", re.S)
PROP_MATCH = re.compile(r"以第(\d+)镜的([红橙黄绿蓝紫]色?)[^。；，,]{1,20}?为准[，,]\s*统一第([\d、，,和及]+)镜(?:的|中)[^。]*[。！!\s]*")


def pickup_indices(selection, count):
    names = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
    picks = []
    for word in re.findall(r"\d+|[一二两三四五六七八九十]+", selection):
        word = word.replace("两", "二")
        number = int(word) if word.isascii() else names.index(word) + 1 if word in names else 0
        if not 1 <= number <= count:
            return []
        if number not in picks:
            picks.append(number)
    return picks


def uid():
    return uuid.uuid4().hex


def stamp():
    return datetime.now(timezone.utc).isoformat()


def requested_film_model(creator_notes):
    for text in reversed(creator_notes):
        choices = FILM_VIDEO_MODEL.findall(text)
        if choices:
            value = choices[-1].lower()
            return "wan" if value.startswith("wan") else "auto" if value.startswith("自动") else "h3"
    return "auto"


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def workspace_home():
    """Keep existing installations on their populated data directory."""
    legacy = (
        Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VIDEOENGINE" / "workspace"
    )
    old_db = legacy / "workspace.sqlite3"
    if any((DEFAULT_HOME / p).exists() for p in (MARK, "projects", DB)):
        return DEFAULT_HOME
    if not (DEFAULT_HOME / "workspace.sqlite3").exists() and old_db.is_file():
        try:
            with closing(connect(legacy, "ro")) as db:
                if db.execute(
                    "SELECT EXISTS(SELECT 1 FROM projects) OR EXISTS(SELECT 1 FROM profiles WHERE id <> 'default')"
                ).fetchone()[0]:
                    return legacy
        except sqlite3.Error:
            return legacy  # Show recovery for the unreadable original.
    return DEFAULT_HOME


def note(db, project, role, text, kind="text", payload=None, request_key=None):
    db.execute(
        "INSERT INTO messages(project,role,text,kind,payload,request_key,created) VALUES(?,?,?,?,?,?,?)",
        (project, role, text, kind, encode(payload or {}), request_key, stamp()),
    )


def preview_estimate(db, project, shot_count=1, history=()):
    """Use a comparable completed production belonging to the current creator."""
    owner, reference, shots = db.execute(
        "SELECT owner,reference_id,shots FROM projects WHERE id=?", (project,)
    ).fetchone()
    notes = [turn["content"] for turn in history if turn["role"] == "user"]
    model = requested_film_model(notes)
    mode = "rough_cut" if shot_count > 1 else "preview"
    unknown = "首次运行，耗时待测。"
    trial = None
    if mode == "preview":
        try:
            trial = compat07.requested_trial(
                dict(mode=mode, shots=json.loads(shots), video_model=model, creator_notes=notes)
            )
        except (ValueError, OSError):
            # The production path separately enforces the verified self-check.
            return unknown
    previous = db.execute(
        """
        SELECT j.created, m.created
        FROM jobs j JOIN messages m ON m.project=j.project AND m.kind='video'
            AND json_extract(m.payload,'$.job')=j.id
        JOIN projects p ON p.id=j.project
        WHERE j.state='complete' AND p.owner=?
            AND json_extract(j.snapshot,'$.mode')=?
            AND json_extract(j.snapshot,'$.video_model')=?
            AND json_extract(j.plan,'$.shots[0].compat_trial') IS ?
            AND (json_extract(j.snapshot,'$.reference_id') IS NOT NULL)=?
            AND COALESCE(json_array_length(m.payload,'$.shots'),1)=?
            AND json_extract(j.snapshot,'$.source_job') IS NULL
        ORDER BY m.id DESC LIMIT 1""",
        (owner, mode, model, json.dumps(trial, separators=(",", ":")) if trial else None, bool(reference), shot_count),
    ).fetchone()
    if previous:
        try:
            elapsed = datetime.fromisoformat(previous[1]) - datetime.fromisoformat(previous[0])
        except (TypeError, ValueError):
            return unknown
        if elapsed.total_seconds() <= 0:
            return unknown
        minutes, seconds = divmod(round(elapsed.total_seconds()), 60)
        target = "粗剪" if shot_count > 1 else "单镜"
        return f"本机上一次同类制作从确认到{target}可看用了 {minutes} 分 {seconds} 秒。"
    return unknown


def discussion_history(db, project, newest):
    turns = []
    for r in db.execute(
        "SELECT role,kind,text,payload FROM messages WHERE project=? AND kind IN ('text','proposal') ORDER BY id",
        (project,),
    ):
        content = r["text"]
        if r["kind"] == "proposal":
            data = json.loads(r["payload"])
            content = "\n".join([content, data["outline"], *data["shots"]])
        turn = {"role": r["role"], "content": content}
        if r["kind"] == "proposal":
            turn["proposal_shot_count"] = len(data["shots"])
            turn["proposal_shots"] = data["shots"]
            turn["proposal_outline"] = data["outline"]
        turns.append(turn)
    if not turns or turns[-1] != {"role": "user", "content": newest}:
        raise ValueError("缺少当前创作指令。")
    return turns


def ordinal(word):
    if word.isascii():
        return int(word)
    digits = "〇一二三四五六七八九"
    word = word.replace("两", "二")
    if len(word) == 1 and word in digits:
        return digits.index(word)
    if "十" in word:
        tens, _, ones = word.partition("十")
        if (not tens or len(tens) == 1 and tens in digits[1:]) and (not ones or len(ones) == 1 and ones in digits[1:]):
            return (digits.index(tens) if tens else 1) * 10 + (digits.index(ones) if ones else 0)
    return 0


def production_context(db, project):
    from .release_context import running_release

    wid, schema = db.execute("SELECT id,schema_version FROM workspace_identity WHERE singleton=1").fetchone()
    return {"release": running_release(), "workspace_id": wid, "workspace_schema": schema, "project_id": project}


def insert_job(db, project, job, snapshot):
    snapshot["submitted_with"] = production_context(db, project)
    db.execute("INSERT INTO jobs VALUES(?,?,?,NULL,'active',NULL,?)", (job, project, encode(snapshot), stamp()))


def film_versions(db, project):
    # The original video messages establish immutable display order. Explicit selection
    # is persisted in chat, so reopened and pre-versioning projects resolve identically.
    current = db.execute(
        """SELECT json_extract(payload,'$.job') FROM messages WHERE project=? AND
           ((kind='video' AND NOT COALESCE(json_extract(payload,'$.candidate'),0))
            OR (kind='saved_video' AND json_extract(payload,'$.selected')=1))
           ORDER BY id DESC LIMIT 1""", (project,)
    ).fetchone()
    versions = []
    for row in db.execute(
        """SELECT j.id, json_extract(j.snapshot,'$.mode') AS mode,
                  json_extract(j.snapshot,'$.source_job') AS parent,
                  json_extract(j.snapshot,'$.pickup_indices') AS indices,
                  json_extract(j.snapshot,'$.targeted_retake') AS targeted,
                  json_extract(m.payload,'$.production') AS production,
                  json_extract(m.payload,'$.video.sha256') AS video_sha256
           FROM messages m JOIN jobs j ON j.project=m.project AND j.id=json_extract(m.payload,'$.job')
           WHERE m.project=? AND m.kind='video' AND j.state='complete' ORDER BY m.id""", (project,)
    ):
        versions.append(dict(job=row["id"], number=len(versions)+1, source_job=row["parent"],
                             changed_indices=json.loads(row["indices"] or "[]"), mode=row["mode"] or "preview",
                             targeted_retake=bool(row["targeted"]), active=bool(current and current[0]==row["id"]),
                             production=json.loads(row["production"]) if row["production"] else None,
                             video_sha256=row["video_sha256"]))
    return versions


def check_instruction(text):
    if isinstance(text, str) and (reason := safety.check_text(text)):
        raise web.HTTPForbidden(text=reason)


def check_snapshot(snapshot):
    # A replayed job may predate the safeguards. Inspect creative instructions
    # separately instead of scanning serialized paths, IDs or asset metadata.
    for key in ("instruction", "initial_brief", "pickup_note", "outline", "shots", "creator_notes"):
        value = snapshot.get(key)
        for text in value if isinstance(value, list) else [value]:
            check_instruction(text)


def check_export_source(db, project, job):
    row = db.execute("SELECT snapshot FROM jobs WHERE project=? AND id=?", (project, job)).fetchone()
    if row:
        check_snapshot(json.loads(row[0]))


def version_command(db, project, text, verify_asset):
    """Resolve version controls against finished productions without starting a generation."""
    control = re.fullmatch(r"(?:请|帮我)?(恢复到?|切换到|还是用|采用|导出|播放|查看|比较|对比)(.{0,80}?)[。！!\s]*", text)
    if not control:
        return False
    action, description = control.groups()
    compare = action in {"比较", "对比"}
    numbered = re.fullmatch(rf"第\s*({NUMBER})\s*版(?:的)?(?:粗剪|成片|视频)?", description)
    retake = re.fullmatch(rf"(?:第\s*({NUMBER})\s*(?:个)?镜(?:头)?)?(?:重拍|补拍|修改)(?:后)?(?:的)?(?:版本|版|粗剪|成片)", description)
    first = description in {"初版", "首版", "最初的粗剪", "第一次看到的粗剪", "第一次的粗剪", "首版粗剪", "初版粗剪"}
    previous = description in {"前一版", "上一版"}
    current = action == "导出" and description in {"", "这版", "这一版", "当前版本", "本片", "粗剪", "影片"}
    if not (numbered or retake or first or previous or current or (compare and description in {"两版", "前后两版"})):
        return False
    versions = film_versions(db, project)
    active = next((v for v in versions if v["active"]), None)
    if numbered:
        matches = [v for v in versions if v["number"] == ordinal(numbered[1])]
    elif first:
        matches = [v for v in versions if v["mode"] == "rough_cut"][:1]
    elif previous:
        last = db.execute(
            """SELECT json_extract(payload,'$.job') FROM messages WHERE project=? AND
               (kind='video' OR (kind='saved_video' AND
                (json_extract(payload,'$.selected')=1 OR json_extract(payload,'$.compared_candidate')=1)))
               ORDER BY id DESC LIMIT 1""", (project,)
        ).fetchone()
        focus = next((v for v in versions if last and v["job"] == last[0]), active)
        if focus and focus["targeted_retake"]:
            matches = [v for v in versions if v["job"] == focus["source_job"]]
        else:
            matches = [v for v in versions if focus and v["number"] == focus["number"]-1]
    elif retake or compare:
        changed = ordinal(retake[1]) if retake and retake[1] else None
        matches = [v for v in versions if v["targeted_retake"] and (changed is None or v["changed_indices"] == [changed])]
        if compare:
            matches = matches[-1:]
    else:
        matches = [active] if active else []
    if not matches:
        note(db, project, "assistant", "这个项目还没有符合要求的已完成版本。")
        return True
    if retake and len(matches) > 1:
        # A restore selects an older film, but does not erase which candidate
        # the creator explicitly adopted or compared earlier in this conversation.
        matching_jobs = {v["job"]: v for v in matches}
        choices = db.execute(
            """SELECT json_extract(payload,'$.job') FROM messages
               WHERE project=? AND kind='saved_video'
               AND (json_extract(payload,'$.selected')=1 OR json_extract(payload,'$.compared_candidate')=1)
               ORDER BY id DESC""", (project,)
        )
        referred = next((matching_jobs[row[0]] for row in choices if row[0] in matching_jobs), None)
        if referred:
            matches = [referred]
    if len(matches) > 1:
        labels = "、".join(f"第{v['number']}版" for v in matches)
        note(db, project, "assistant", f"有多个重拍版本（{labels}），请用版号指定要{action}的版本。")
        return True
    selected = matches[0]
    if compare:
        matches = [v for v in versions if v["job"] == selected["source_job"]] + matches
    for version in matches:
        row = db.execute("SELECT payload FROM messages WHERE project=? AND kind='video' AND json_extract(payload,'$.job')=?",
                         (project, version["job"])).fetchone()
        data = json.loads(row[0])
        label = f"第 {version['number']} 版"
        if action == "导出":
            check_export_source(db, project, version["job"])
            # A historical message is not proof that the files are still present.
            # Single-shot previews may only have a video, full cuts require all three.
            try:
                for key, name in (("video", "视频"), ("cover", "封面"), ("title_file", "标题")):
                    if key != "video" and key not in data and version["mode"] != "rough_cut":
                        continue
                    asset = data.get(key)
                    if not isinstance(asset, dict) or not asset.get("id") or not asset.get("sha256"):
                        raise ValueError(f"{name}登记不完整，请检查工作区恢复点。")
                    verify_asset(db, project, asset, name)
            except (OSError, ValueError) as exc:
                note(db, project, "assistant", f"{label}暂时无法导出。{exc}", "error")
                return True
            data["export_receipt"] = {
                **production_context(db, project), "job": version["job"], "film_version": version["number"],
                "produced_with": version["production"],
                "sha256": {k: data[k]["sha256"] for k in ("video", "cover", "title_file") if k in data},
            }
            note(db, project, "assistant", f"{label}的导出文件已就绪。发布时请主动声明 AI 生成内容，并使用平台提供的标识。", "export", data)
        elif action.startswith("恢复") or action in {"切换到", "还是用", "采用"}:
            note(db, project, "assistant", f"已采用{label}。", "saved_video", dict(data, selected=True))
        else:
            if compare and version["job"] == selected["job"]:
                data["compared_candidate"] = True
            note(db, project, "assistant", f"{label}。", "saved_video", data)
    return True


def recall(db, project, text, verify_asset):
    """Resolve explicit viewing commands to the files and plan already saved."""
    if version_command(db, project, text, verify_asset):
        return True
    match = re.fullmatch(
        r"(?:请|帮我)?(?:再|重新)?(?:看(?:一下|看)?|查看|播放|回放|打开)(?:刚才的|这次的|我的|已生成的|本片的)?"
        r"(粗剪|成片|预览|样片|视频|镜头视频|剧本和分镜|剧本|分镜|参考图|首帧)[。！!\s]*",
        text,
    )
    if not match:
        return False
    item = match[1]
    kind = "plan" if item in {"剧本和分镜", "剧本", "分镜"} else "video"
    row = db.execute(
        "SELECT payload FROM messages WHERE project=? AND kind=? ORDER BY id DESC LIMIT 1",
        (project, kind),
    ).fetchone()
    active = next((v for v in film_versions(db, project) if v["active"]), None)
    if active and kind == "video":
        row = db.execute("SELECT payload FROM messages WHERE project=? AND kind='video' AND json_extract(payload,'$.job')=?",
                         (project, active["job"])).fetchone()
    elif active and kind == "plan" and not re.search("刚才的|这次的", text):
        # While a new job is in progress show its latest plan. After completion,
        # a restored version or an unadopted candidate may differ from that plan.
        saved = db.execute(
            """SELECT j.plan FROM jobs j JOIN projects p ON j.project=p.id
               WHERE p.id=? AND j.id=? AND p.status='completed'""", (project, active["job"])
        ).fetchone()
        if saved and saved["plan"]:
            plan = json.loads(saved["plan"])
            data = {key: plan[key] for key in ("script", "segments", "shots") if key in plan}
            note(db, project, "assistant", f"这是当前采用的第 {active['number']} 版的{item}。", "saved_plan", data)
            return True
    if item == "参考图":
        ref = db.execute(
            "SELECT a.id,a.name,a.sha256 FROM projects p JOIN assets a ON a.id=p.reference_id WHERE p.id=?",
            (project,),
        ).fetchone()
        if ref:
            data = dict(ref, url=f"/api/projects/{project}/assets/{ref['id']}")
            note(
                db, project, "assistant", "当前采用的参考图。", "saved_reference", data
            )
            return True
    if not row:
        note(db, project, "assistant", f"这个项目还没有保存可查看的{item}。")
    else:
        data = json.loads(row["payload"])
        if item in {"参考图", "首帧"}:
            note(
                db,
                project,
                "assistant",
                f"上次制作实际使用的{item}。",
                "saved_reference",
                data["reference" if item == "参考图" else "first_frame"],
            )
        else:
            note(
                db,
                project,
                "assistant",
                f"这是项目已保存的{item}。",
                "saved_" + kind,
                data,
            )
    return True


@web.middleware
async def local_api(request, handler):
    origin = request.headers.get("Origin")
    host = request.host.partition(":")[0].lower()
    if host not in {"127.0.0.1", "localhost"} or (
        origin and origin != "http://" + request.host
    ):
        raise web.HTTPForbidden(text="请在本机工作台中操作。")
    try:
        return await handler(request)
    except (web.HTTPException, asyncio.CancelledError):
        raise
    except RecoveryError as exc:
        raise web.HTTPServiceUnavailable(text=f"{exc} 请打开「工作区恢复」。") from exc
    except Exception:
        logging.exception("Workspace request failed")
        raise web.HTTPInternalServerError(
            text="处理请求失败，请重新打开项目查看已保存的进度。"
        )


def attach_favicon(app):
    # Browsers may request the conventional URL even on a recovery page.
    async def icon(request):
        return web.FileResponse(
            STATIC / "favicon.svg",
            headers={"Content-Type": "image/svg+xml", "Cache-Control": "no-cache"},
        )

    app.router.add_get("/favicon.ico", icon)
    app.router.add_get("/ui/favicon.svg", icon)


class Workspace:
    def __init__(self, home, recovery=None, *, new_workspace=False):
        self.home = home.resolve()
        self._publishing = asyncio.Lock()
        self._revision = uuid.uuid4().hex
        self.selfcheck = None
        if installed_check := os.environ.get("VIDEOENGINE_SELFCHECK_DIR"):
            folder = Path(installed_check)
            try:
                proof = json.loads((folder / "verified.json").read_bytes())
                clip = folder / "shot.mp4"
                if proof.get("state") == "passed" and proof.get("video_sha256") == digest(clip):
                    self.selfcheck = clip
            except (OSError, ValueError):
                logging.warning("安装自检记录或影片无法读取。")
        self.recovery = recovery or Recovery(
            self.home.with_name(self.home.name + ".recovery")
        )
        active = None if new_workspace else self.recovery.active()
        self.wid, state = self.recovery.preflight(
            self.home, active["id"] if active else None
        )
        self.terms = terms.LocalTerms(self.recovery.root, self.wid)
        if state == "upgrade":
            with closing(connect(self.home, "ro")) as db:
                titles = [r[0] for r in db.execute("SELECT title FROM projects ORDER BY updated DESC")]
            raise MigrationRequired(self.wid, titles)
        self.home.mkdir(parents=True, exist_ok=True)
        self.tasks = set()
        self.gpu = asyncio.Lock()
        with closing(connect(self.home, "rwc" if state == "new" else "rw")) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS projects(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES profiles(id), title TEXT NOT NULL,
                    status TEXT NOT NULL, phase TEXT NOT NULL DEFAULT '', outline TEXT NOT NULL DEFAULT '',
                    shots TEXT NOT NULL DEFAULT '[]', reference_id TEXT, updated TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), role TEXT NOT NULL,
                    text TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, request_key TEXT,
                    created TEXT NOT NULL, UNIQUE(project,request_key));
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
                    snapshot TEXT NOT NULL, plan TEXT, state TEXT NOT NULL, error TEXT, created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS assets(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), kind TEXT NOT NULL,
                    name TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL);
            """)
            memory.init(db)
            set_identity(db, self.wid)
            db.execute("INSERT OR IGNORE INTO profiles VALUES('default','本机创作者')")
            for p in db.execute(
                "SELECT id,status,outline FROM projects WHERE status IN ('discussing','queued','planning','rendering')"
            ).fetchall():
                if p["status"] == "discussing":
                    status = "awaiting" if p["outline"] else "draft"
                    message = "上次整理时工作台已关闭。可以接着说明想法。"
                else:
                    status = "failed"
                    message = "上次制作中断。继续制作时会先校验已保存的素材。"
                db.execute(
                    "UPDATE projects SET status=?, phase=? WHERE id=?",
                    (status, message, p["id"]),
                )
                db.execute(
                    "UPDATE jobs SET state='interrupted' WHERE project=? AND state='active'",
                    (p["id"],),
                )
                note(db, p["id"], "assistant", message)
        write_json(self.home / MARK, {"id": self.wid})
        self.recovery.select(self.home, self.wid)
        points = self.recovery.points(self.wid)
        with self.db() as db:
            latest = db.execute(
                "SELECT id FROM jobs WHERE state='complete' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        if (
            state != "existing"
            or not points
            or (
                latest
                and not self.recovery.contains_job(self.wid, points[0], latest[0])
            )
        ):
            self.checkpoint("启动保护", latest[0] if latest else None)

    def checkpoint(self, reason, version=None):
        try:
            return self.recovery.checkpoint(self.home, self.wid, reason, version)
        except (RecoveryError, OSError, sqlite3.Error) as exc:
            self.recovery.last_error = str(exc)
            logging.exception("Workspace backup failed")
            return None

    @contextmanager
    def db(self):
        try:
            con = connect(self.home, "rw")
        except sqlite3.Error as exc:
            raise RecoveryError(f"原工作区数据库无法打开：{self.home / DB}") from exc
        con.row_factory = sqlite3.Row
        try:
            try:
                con.execute("PRAGMA foreign_keys=ON")
                con.execute("BEGIN")
                row = con.execute(
                    "SELECT id,schema_version FROM workspace_identity WHERE singleton=1"
                ).fetchone()
                if not row or row[0] != self.wid:
                    raise RecoveryError("当前数据库与工作区记录不符。")
                check_format(row[1])
                if row[1] == 0:
                    raise RecoveryError("工作区格式已变更，请重新打开工作台。")
            except sqlite3.DatabaseError as exc:
                raise RecoveryError("当前工作区数据库损坏或已被替换。") from exc
            with con:
                yield con
            # The workspace has one writer. Invalidate after commit, including
            # changes to messages, suggestions or media with unchanged timestamps.
            if con.total_changes:
                self._revision = uuid.uuid4().hex
        finally:
            con.close()

    def start(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @staticmethod
    def profile(request, db):
        user = request.cookies.get("ve_profile", "default")
        if request.headers.get("X-VE-Profile", user) != user:
            raise web.HTTPConflict(text="当前用户已更换，请重新打开工作台。")
        if not db.execute("SELECT 1 FROM profiles WHERE id=?", (user,)).fetchone():
            raise web.HTTPForbidden(text="请选择本地用户。")
        return user

    def project(self, request, db):
        user = self.profile(request, db)
        row = db.execute(
            "SELECT * FROM projects WHERE id=? AND owner=?",
            (request.match_info["pid"], user),
        ).fetchone()
        if row is None:
            raise web.HTTPNotFound(text="当前本地用户中找不到这个项目。")
        self.terms.require(user)
        return row

    def snapshot(self, db, p):
        project = dict(p)
        project["shots"] = json.loads(p["shots"])
        project["versions"] = film_versions(db, p["id"])
        project["first_frames"] = frames.versions(db, p["id"])
        project["active_version_job"] = next((v["job"] for v in project["versions"] if v["active"]), None)
        project["messages"] = []
        for row in db.execute(
            "SELECT id,role,text,kind,payload,created FROM messages WHERE project=? ORDER BY id",
            (p["id"],),
        ):
            msg = dict(row)
            msg["payload"] = json.loads(msg["payload"])
            project["messages"].append(msg)
        project["suggestion"] = memory.current(db, p["owner"], p["id"])
        if p["status"] == "failed":
            job = db.execute(
                "SELECT id,state,snapshot,plan FROM jobs WHERE project=? ORDER BY rowid DESC LIMIT 1",
                (p["id"],),
            ).fetchone()
            if job and job["state"] in {"failed", "interrupted"}:
                snapshot = json.loads(job["snapshot"])
                if snapshot.get("mode") == "rough_cut":
                    total = len((json.loads(job["plan"]) if job["plan"] else snapshot)["shots"])
                    completed = sorted(m["payload"]["index"] for m in project["messages"]
                                       if m["kind"] == "shot_ready" and m["payload"]["job"] == job["id"])
                    project["resume"] = dict(job=job["id"], state=job["state"], total=total, completed=completed,
                                             next_shot=next((i for i in range(1, total + 1) if i not in completed), None))
        return project

    async def profiles(self, request):
        with self.db() as db:
            user = self.profile(request, db)
            rows = db.execute("SELECT id,name FROM profiles ORDER BY rowid").fetchall()
            state = {"active": user, "profiles": [dict(r) for r in rows], "terms": self.terms.status(user)}
            if self.selfcheck:
                state["selfcheck"] = "/api/selfcheck/shot.mp4"
            return web.json_response(state, headers={"Cache-Control": "no-store"})

    async def update_terms(self, request):
        data = await terms.submission(request)
        with self.db() as db:
            state = self.terms.update(self.profile(request, db), data)
        return web.json_response(state, headers={"Cache-Control": "no-store"})

    async def switch_profile(self, request):
        data = await request.json()
        with self.db() as db:
            user = data.get("id")
            if user:
                if not db.execute(
                    "SELECT 1 FROM profiles WHERE id=?", (user,)
                ).fetchone():
                    raise web.HTTPNotFound(text="找不到本地用户。")
            else:
                name = str(data.get("name", "")).strip()
                if not 1 <= len(name) <= 48:
                    raise web.HTTPBadRequest(text="请输入 1 至 48 字的本地用户名。")
                user = uid()
                try:
                    db.execute("INSERT INTO profiles VALUES(?,?)", (user, name))
                except sqlite3.IntegrityError:
                    raise web.HTTPConflict(text="已有同名用户，可从列表中选择。")
        out = web.json_response({"id": user})
        out.set_cookie(
            "ve_profile", user, httponly=True, samesite="Strict", max_age=31536000
        )
        return out

    async def projects(self, request):
        with self.db() as db:
            user = self.profile(request, db)
            self.terms.require(user)
            if request.method == "POST":
                project = uid()
                db.execute(
                    "INSERT INTO projects(id,owner,title,status,updated) VALUES(?,?,?,'draft',?)",
                    (project, user, "新项目", stamp()),
                )
                return web.json_response({"id": project}, status=201)
            rows = db.execute(
                "SELECT id,title,status,updated FROM projects WHERE owner=? ORDER BY updated DESC",
                (user,),
            )
            return web.json_response([dict(row) for row in rows])

    async def get_project(self, request):
        revision = self._revision
        with self.db() as db:
            p = self.project(request, db)
            headers = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
            if p["status"] in BUSY:
                last = db.execute(
                    "SELECT MAX(id) FROM messages WHERE project=?", (p["id"],)
                ).fetchone()[0]
                key = json.dumps([revision, dict(p), last]).encode()
                tag = '"' + hashlib.sha256(key).hexdigest() + '"'
                headers["ETag"] = tag
                if request.headers.get("If-None-Match") == tag:
                    return web.Response(status=304, headers=headers)
            return web.json_response(self.snapshot(db, p), headers=headers)

    async def publish_assist(self, request):
        if request.headers.get("Origin") != "http://" + request.host:
            raise web.HTTPForbidden(text="请从本机工作台的导出结果打开。")
        if request.query_string or request.can_read_body:
            raise web.HTTPBadRequest(text="发布辅助不接受外部网址、路径或其他参数。")
        action = request.match_info["action"]
        mid = request.match_info["mid"]
        if self._publishing.locked():
            raise web.HTTPConflict(text="正在核对另一份导出素材，请稍后再试。")
        try:
            async with self._publishing:
                with self.db() as db:
                    project = self.project(request, db)["id"]
                    row = db.execute(
                        "SELECT payload FROM messages WHERE project=? AND id=? AND role='assistant' AND kind='export'",
                        (project, mid),
                    ).fetchone()
                    if not row:
                        raise web.HTTPNotFound(text="当前项目中找不到这条导出记录，请重新选择要导出的版本。")
                    export = publishing.bind(db, project, mid, json.loads(row[0]),
                                             film_versions(db, project), self.wid, allow_preview=action == "open-douyin")
                    if action in {"open-douyin", "open-upload"}:
                        terms.require_disclosure(request)
                    check_export_source(db, project, export.job)
                result = await asyncio.to_thread(publishing.assist, self.home, export, action)
        except ValueError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
        except PermissionError as exc:
            raise web.HTTPForbidden(text="没有权限访问导出素材或打开所选入口，请检查本机权限。") from exc
        except (AttributeError, OSError, NotImplementedError) as exc:
            hint = {"open-douyin": "无法启动默认浏览器，请检查默认浏览器设置和导出文件。",
                    "open-upload": "无法启动默认浏览器，请检查默认浏览器设置和导出文件。",
                    "open-folder": "无法打开文件夹，请检查原件和磁盘连接。",
                    "save-copy": "无法另存，请检查磁盘空间和文件夹权限。"}
            raise web.HTTPServiceUnavailable(text=hint.get(action, "无法读取本地素材，请检查工作区。")) from exc
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    def unfinished_media(self, db, project):
        last = db.execute(
            "SELECT * FROM jobs WHERE project=? ORDER BY rowid DESC LIMIT 1", (project,)
        ).fetchone()
        if (
            not last
            or last["state"] not in {"failed", "interrupted"}
        ):
            return None
        if json.loads(last["snapshot"]).get("mode") == "rough_cut":
            return last
        if not last["plan"]:
            return None
        output = self.home / "projects" / project / "productions" / last["id"]
        records = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in output.rglob("*-job.json")
        ]
        # The local process may have stopped between submission and download.
        # Its persisted prompt ID is the only safe way to resume that submission.
        if records and all(
            rec.get("state") not in {"rejected", "failed"} for rec in records
        ):
            return last
        return None

    async def message(self, request):
        data = await request.json()
        text = str(data.get("text", "")).strip()
        key = str(data.get("request_id", "")).strip()
        if not 1 <= len(text) <= 8000 or not 1 <= len(key) <= 128:
            raise web.HTTPBadRequest(text="请输入有效的聊天内容。")
        work = None
        with self.db() as db:
            p = self.project(request, db)
            project, user = p["id"], p["owner"]
            if db.execute(
                "SELECT 1 FROM messages WHERE project=? AND request_key=?",
                (project, key),
            ).fetchone():
                return web.json_response({"id": project})
            check_instruction(text)
            stage = "storyboard" if p["outline"] else "concept"
            note(db, project, "user", text, request_key=key)
            try:
                frame = frames.interpret(db, p, text, ordinal)
            except ValueError as exc:
                note(db, project, "assistant", str(exc))
                db.execute("UPDATE messages SET kind='control' WHERE project=? AND request_key=?", (project, key))
                return web.json_response({"id": project})
            if not frame and recall(db, project, text, self.verified_asset_path):
                db.execute(
                    "UPDATE messages SET kind='control' WHERE project=? AND request_key=?",
                    (project, key),
                )
                db.execute("UPDATE projects SET updated=? WHERE id=?", (stamp(), project))
                return web.json_response({"id": project})
            previous_defaults = memory.preferences(db, user, project)["defaults"]
            response = {"handled": False} if frame else memory.handle(db, user, project, stage, text)
            if p["status"] in BUSY and not response["handled"]:
                raise web.HTTPConflict(text=p["phase"] or "正在处理上一条请求。")
            if response.get("reply") and (
                response["handled"]
                or previous_defaults
                != memory.preferences(db, user, project)["defaults"]
            ):
                note(db, project, "assistant", response["reply"], "preference")
            if frame:
                db.execute("UPDATE messages SET kind='control' WHERE project=? AND request_key=?", (project, key))
                work = self.frame_request(db, p, frame)
            elif response["handled"]:
                db.execute(
                    "UPDATE messages SET kind='preference' WHERE project=? AND request_key=?",
                    (project, key),
                )
            elif (selection := RETAKE.fullmatch(text) or PICKUP.fullmatch(text)) or (recut := RECUT.fullmatch(text)):
                target = selection if selection and selection.re is RETAKE else None
                direction = ((selection[2] if selection else recut[1]) or "").strip()
                db.execute("UPDATE messages SET kind='control' WHERE project=? AND request_key=?", (project, key))
                versions = film_versions(db, project)
                version_match = re.search(rf"(?:以|基于)第({NUMBER})版", direction)
                base = next((v for v in versions if v["number"] == ordinal(version_match[1])), None) if version_match else next(
                    (v for v in versions if v["active"]), None)
                if not base or base["mode"] != "rough_cut":
                    note(db, project, "assistant", "请在完成的粗剪上指定需要按原分镜补拍的镜号。")
                else:
                    source = db.execute("SELECT id,snapshot FROM jobs WHERE project=? AND id=?", (project, base["job"])).fetchone()
                    snapshot = json.loads(source["snapshot"])
                    count = len(snapshot["shots"])
                    indices = pickup_indices(selection[1], count) if selection else []
                    use_frame = target and re.fullmatch(
                        r"(?:用|使用|采用|按)(?:本镜)?(?:当前)?(?:已确认|已采用|选定)的?首帧[。！!]?", direction
                    )
                    replacement = None
                    if use_frame and indices:
                        replacement = next((f for f in frames.versions(db, project)
                                            if f["shot"] == indices[0] and f["selected"]), None)
                    prop = PROP_MATCH.fullmatch(direction) if not selection and direction else None
                    if target and not direction:
                        note(db, project, "assistant", f"要怎样改第 {target[1]} 镜？请把镜号和希望看到的变化写在一起。")
                    elif target and re.search(r"(?:全片|全部镜头|所有镜头|其[他余]镜头)(?:统一)?(?:换|更换|修改|改为|改成|调整|重拍|镜像)", direction):
                        note(db, project, "assistant", "这项修改也会影响其他镜头。请确认要扩大范围，或说明只在指定镜头里做的改变。")
                    elif not selection and direction and not prop:
                        note(db, project, "assistant", "可以直接按原素材重剪，或指定道具参考，例如「按原素材重剪。以第3镜的红色道具为准，统一第1、2镜的道具」。")
                    elif prop and (not 1 <= int(prop[1]) <= count or not pickup_indices(prop[3], count)
                                   or int(prop[1]) in pickup_indices(prop[3], count)):
                        note(db, project, "assistant", "请指定有效的参考镜号和其他需要校正的镜号。")
                    elif selection and not indices:
                        note(db, project, "assistant", "镜号超出这一版的分镜范围。")
                    elif use_frame and not replacement:
                        note(db, project, "assistant", f"请先确认第 {indices[0]} 镜要使用的首帧。未开始重拍。")
                    else:
                        job = uid()
                        snapshot.update(source_job=source["id"], pickup_indices=indices, pickup_note=direction,
                                        source_production={"job": base["job"], "film_version": base["number"],
                                                           "production": base["production"], "video_sha256": base["video_sha256"]})
                        snapshot.pop("targeted_retake", None)
                        snapshot.pop("replaced_opening", None)
                        if target:
                            snapshot["targeted_retake"] = True
                        if replacement:
                            self.frame_asset_path(db, project, replacement["image"])
                            binding = {k: replacement[k] for k in ("shot", "version", "image")}
                            snapshot.setdefault("selected_frames", {})[str(indices[0])] = dict(binding, kind="candidate")
                            snapshot["replaced_opening"] = indices[0]
                        if prop:
                            snapshot["prop_match"] = dict(reference_shot=int(prop[1]), shots=pickup_indices(prop[3], count), color=prop[2])
                        insert_job(db, project, job, snapshot)
                        db.execute("UPDATE projects SET status='queued',phase='等待补拍' WHERE id=?", (project,))
                        names = "、".join(map(str, indices))
                        note(db, project, "assistant", (f"只重拍第 {names} 镜，其他镜头沿用第 {base['number']} 版的源片、剪法和声音。" if target
                                                      else f"按原分镜补拍第 {names} 镜，其余镜头沿用这版源片。" if selection
                                                      else "采用这版全部源片重新剪辑。"),
                             "confirmed", snapshot)
                        work = ("render", (project, job, snapshot))
            elif p["status"] == "failed" and text.rstrip("。！!") in RETRY and (
                last_frame := db.execute("SELECT id,snapshot FROM jobs WHERE project=? "
                                         "ORDER BY rowid DESC LIMIT 1", (project,)).fetchone()
            ) and json.loads(last_frame["snapshot"]).get("mode") in {"frame_image", "frame_motion"}:
                snapshot = json.loads(last_frame["snapshot"])
                db.execute("UPDATE messages SET kind='control' WHERE project=? AND request_key=?", (project, key))
                db.execute("UPDATE jobs SET state='active',error=NULL WHERE id=?", (last_frame["id"],))
                db.execute("UPDATE projects SET status='queued',phase='继续首帧工单' WHERE id=?", (project,))
                work = ("image" if snapshot["mode"] == "frame_image" else "render", (project, last_frame["id"], snapshot))
            elif p["status"] == "discussion_failed" and text.rstrip(
                "。！!"
            ) in RETRY | {"重试对话"}:
                db.execute(
                    "UPDATE messages SET kind='control' WHERE project=? AND request_key=?",
                    (project, key),
                )
                latest = db.execute(
                    "SELECT text FROM messages WHERE project=? AND role='user' AND kind='text' ORDER BY id DESC LIMIT 1",
                    (project,),
                ).fetchone()
                if latest:
                    history = discussion_history(db, project, latest["text"])
                    prefs = memory.preferences(db, user, project)["effective"]
                    db.execute(
                        "UPDATE projects SET status='discussing',phase='正在重新整理你的想法' WHERE id=?",
                        (project,),
                    )
                    work = ("discuss", (project, user, history, prefs))
            elif (
                CONFIRM.fullmatch(text)
                or text.rstrip("。！!") in RETRY | REPEAT_PREVIEW
            ):
                db.execute(
                    "UPDATE messages SET kind='control' WHERE project=? AND request_key=?",
                    (project, key),
                )
                another_version = (
                    p["status"] == "completed"
                    and text.rstrip("。！!") in REPEAT_PREVIEW
                )
                if (
                    p["status"] not in {"awaiting", "failed"} and not another_version
                ) or not p["outline"]:
                    note(
                        db,
                        project,
                        "assistant",
                        "请先告诉我想拍什么，确认这一版拍摄安排后就可以制作。",
                    )
                else:
                    previous = (
                        self.unfinished_media(db, project)
                        if p["status"] == "failed"
                        else None
                    )
                    if previous:
                        job = previous["id"]
                        snapshot = json.loads(previous["snapshot"])
                        db.execute(
                            "UPDATE jobs SET state='active',error=NULL WHERE id=?",
                            (job,),
                        )
                        note(db, project, "assistant", "正在恢复上一笔本地制作工单。")
                    else:
                        job = uid()
                        snapshot = {
                            "outline": p["outline"],
                            "shots": json.loads(p["shots"]),
                            "preferences": memory.preferences(db, user, project)[
                                "effective"
                            ],
                            "reference_id": p["reference_id"],
                            "creator_notes": [
                                r["text"]
                                for r in db.execute(
                                    "SELECT text FROM messages WHERE project=? AND role='user' AND kind='text' ORDER BY id",
                                    (project,),
                                )
                            ],
                        }
                        mode = "rough_cut" if len(snapshot["shots"]) > 1 else "preview"
                        selected = {str(item["shot"]): {"kind": "candidate", "shot": item["shot"],
                                                       "version": item["version"], "image": item["image"]}
                                    for item in frames.versions(db, project) if item["selected"]}
                        if selected:
                            snapshot["selected_frames"] = selected
                            if mode == "preview" and "1" in selected:
                                snapshot.update(selected_frame=selected["1"], reference_id=selected["1"]["image"]["id"])
                        snapshot["video_model"] = requested_film_model(snapshot["creator_notes"])
                        # Repeat the confirmed storyboard. Frame generation and still-to-motion
                        # jobs have their own required inputs and cannot supply a film mode.
                        snapshot["mode"] = mode
                        if mode == "rough_cut" and snapshot["video_model"] in ("auto", "h3"):
                            snapshot["prepare_storyboard_frames"] = True
                        insert_job(db, project, job, snapshot)
                        note(
                            db,
                            project,
                            "assistant",
                            ("拍摄安排已确认，开始逐镜制作粗剪。" if mode == "rough_cut" else "拍摄安排已确认，开始制作单镜预览。"),
                            "confirmed",
                            snapshot,
                        )
                    db.execute(
                        "UPDATE projects SET status='queued',phase=? WHERE id=?",
                        ("等待本机制作", project),
                    )
                    work = ("render", (project, job, snapshot))
            else:
                history = discussion_history(db, project, text)
                # popups are delivered only on a real turn, never when polling.
                memory.suggest(db, user, project, stage)
                prefs = memory.preferences(db, user, project)["effective"]
                db.execute(
                    "UPDATE projects SET status='discussing',phase=?,title=? WHERE id=?",
                    (
                        "正在整理你的想法",
                        text[:22] if p["title"] == "新项目" else p["title"],
                        project,
                    ),
                )
                work = ("discuss", (project, user, history, prefs))
            # Still inside the transaction. Refusal rolls back notes and job
            # transitions together and cannot start a background task.
            if work:
                if work[0] == "discuss":
                    for turn in work[1][2]:
                        if turn["role"] == "user":
                            check_instruction(turn["content"])
                else:
                    check_snapshot(work[1][2])
            db.execute("UPDATE projects SET updated=? WHERE id=?", (stamp(), project))
        if work:
            handler = {"render": self.produce, "discuss": self.discuss, "image": self.produce_frame}[work[0]]
            self.start(handler(*work[1]))
        return web.json_response({"id": project}, status=202)

    def frame_request(self, db, p, request):
        project, action, index = p["id"], request["action"], request["shot"]
        item = request["item"]
        if action == "reuse":
            self.frame_asset_path(db, project, item["image"])
            source = request["source"]
            existing = next((v for v in frames.versions(db, project)
                             if v["shot"] == index and v.get("reused") and v.get("source") == source), None)
            item = existing or dict(shot=index, version=request["version"], image=item["image"], model=item["model"],
                                    instruction=item["instruction"], source=source, job=item["job"], reused=True, selected=False)
            if not existing:
                note(db, project, "assistant", f"第 {index} 镜沿用第 {source['shot']} 镜首帧第 {source['version']} 版。",
                     "frame_candidate", item)
            action = "select"
        if action == "select" or (action == "animate" and not item["selected"]):
            note(db, project, "assistant", f"已采用第 {index} 镜首帧第 {item['version']} 版。",
                 "frame_selected", dict(item, selected=True))
        if action == "select":
            return None
        if action == "inspect":
            note(db, project, "assistant", f"第 {index} 镜首帧第 {item['version']} 版。", "saved_reference", item["image"])
            return None
        job = uid()
        prefs = memory.preferences(db, p["owner"], project)["effective"]
        snapshot = {k: request[k] for k in ("shot", "action", "source", "instruction", "version")}
        snapshot.update(mode="frame_motion" if action == "animate" else "frame_image",
                        preferences=prefs, return_status=p["status"] if p["status"] != "failed" else
                        ("awaiting" if p["outline"] else "draft"))
        if action == "generate" and not p["outline"]:
            snapshot["initial_brief"] = request["instruction"]
        if action == "animate":
            snapshot.update(video_model="h3", reference_id=item["image"]["id"], selected_frame=request["source"])
        phase = {"generate": "正在用 Ming 制作首帧", "edit": "正在用 H3-Image 编辑已选图像",
                 "animate": "正在用已确认的首帧制作 H3 镜头"}[action]
        if action == "edit" and request["source"].get("shot") is not None:
            origin = request["source"]
            phase = f"正在用 H3-Image 编辑第 {origin['shot']} 镜首帧第 {origin['version']} 版"
        insert_job(db, project, job, snapshot)
        db.execute("UPDATE projects SET status='queued',phase=? WHERE id=?", (phase, project))
        note(db, project, "assistant", f"第 {index} 镜 · {phase}。", "frame_pending", {"job": job, "shot": index})
        return ("render" if action == "animate" else "image", (project, job, snapshot))

    def verified_asset_path(self, db, project, asset, label):
        row = db.execute("SELECT path,sha256 FROM assets WHERE project=? AND id=?", (project, asset["id"])).fetchone()
        if not row or row["sha256"] != asset["sha256"]:
            raise ValueError(f"{label}与登记版本不一致。")
        path = publishing.project_path(self.home, project, row["path"])
        try:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != asset["sha256"]:
                    raise ValueError(f"{label}文件内容发生变化，请检查原文件或工作区恢复点。")
        except FileNotFoundError as exc:
            raise ValueError(f"{label}文件缺失，请检查原文件或工作区恢复点。") from exc
        return path

    def frame_asset_path(self, db, project, image):
        return self.verified_asset_path(db, project, image, "已选择的首帧")

    async def produce_frame(self, project, job, snapshot):
        output = self.home / "projects" / project / "productions" / job
        def progress(message):
            self.phase(project, "rendering", message)

        source, prompt = snapshot["source"], snapshot["instruction"]
        try:
            output.mkdir(parents=True, exist_ok=True)
            async with self.gpu:
                progress("正在准备本地首帧模型")
                if snapshot["action"] == "edit":
                    from . import first_frame_editor
                    with self.db() as db:
                        reference = self.frame_asset_path(db, project, source["image"])
                    path = await asyncio.to_thread(first_frame_editor.edit, reference, prompt, output, progress)
                    model = "h3-image"
                else:
                    from . import first_frame_ming
                    wide = snapshot["preferences"].get("aspect_ratio") == "横屏"
                    width, height = (1024, 768) if wide else (768, 1024)
                    path = await asyncio.to_thread(first_frame_ming.generate, prompt, output, progress,
                                                   width=width, height=height)
                    model, source = "ming", None
                path = Path(path)
                path.resolve().relative_to(output.resolve())
                with Image.open(path) as im:
                    if im.format != "PNG" or getattr(im, "is_animated", False):
                        raise ValueError("首帧模型必须返回单张 PNG。")
                    im.verify()
                with self.db() as db:
                    image = self.register(db, project, path, "frame_image", path.name)
                    item = dict(shot=snapshot["shot"], version=snapshot["version"], job=job, image=image,
                                model=model, instruction=prompt, source=source, selected=False)
                    note(db, project, "assistant", f"第 {item['shot']} 镜首帧第 {item['version']} 版已生成，待确认。",
                         "frame_candidate", item)
                    db.execute("UPDATE jobs SET state='complete' WHERE id=?", (job,))
                    db.execute("UPDATE projects SET status=?,phase='',updated=? WHERE id=?",
                               (snapshot["return_status"], stamp(), project))
                    if snapshot.get("initial_brief"):
                        brief = snapshot["initial_brief"]
                        db.execute("UPDATE projects SET outline=?,shots=?,status='awaiting',"
                                   "title=CASE WHEN title='新项目' THEN ? ELSE title END WHERE id=?",
                                   (brief, encode([brief]), brief[:42], project))
                await asyncio.to_thread(self.checkpoint, "首帧候选完成", job)
        except Exception as exc:
            logging.exception("First frame failed")
            reason = str(exc)[:700] or type(exc).__name__
            with self.db() as db:
                db.execute("UPDATE jobs SET state='failed',error=? WHERE id=?", (reason, job))
                db.execute("UPDATE projects SET status='failed',phase=?,updated=? WHERE id=?", (reason, stamp(), project))
                note(db, project, "assistant", "首帧工单未完成。" + reason, "error", {"job": job})

    async def discuss(self, project, user, history, prefs):
        try:
            from . import planner

            result = await asyncio.to_thread(planner.discuss, history, prefs)
            ready = bool(
                result["ready"] and result.get("outline") and result.get("shots")
            )
            outline, shots = (result["outline"], result["shots"]) if ready else ("", [])
            with self.db() as db:
                db.execute(
                    "UPDATE projects SET status=?,phase='',outline=?,shots=?,updated=? WHERE id=?",
                    (
                        "awaiting" if ready else "draft",
                        outline,
                        encode(shots),
                        stamp(),
                        project,
                    ),
                )
                note(
                    db,
                    project,
                    "assistant",
                    result["reply"],
                    "proposal" if ready else "text",
                    {
                        "outline": outline,
                        "shots": shots,
                        "estimate": preview_estimate(db, project, len(shots), history),
                    }
                    if ready
                    else {},
                )
                if ready:
                    memory.suggest(db, user, project, "storyboard")
        except Exception as exc:
            logging.exception("Local discussion failed")
            with self.db() as db:
                db.execute(
                    "UPDATE projects SET status='discussion_failed',phase=? WHERE id=?",
                    ("本地对话暂未完成", project),
                )
                note(
                    db,
                    project,
                    "assistant",
                    "本地对话未完成。" + str(exc)[:550],
                    "error",
                )

    def phase(self, project, state, text):
        with self.db() as db:
            db.execute(
                "UPDATE projects SET status=?,phase=?,updated=? WHERE id=?",
                (state, str(text), stamp(), project),
            )

    def register(self, db, project, path, kind, name):
        root = (self.home / "projects" / project).resolve()
        relative = path.resolve().relative_to(root).as_posix()
        aid = uid()
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        db.execute(
            "INSERT INTO assets VALUES(?,?,?,?,?,?)",
            (aid, project, kind, name, relative, digest),
        )
        return {
            "id": aid,
            "url": f"/api/projects/{project}/assets/{aid}",
            "name": name,
            "sha256": digest,
        }

    def media_assets(self, db, project, directory, files):
        assets = {}
        for kind, filename in files.items():
            path = (directory / filename).resolve()
            path.relative_to(directory.resolve())
            assets[kind] = self.register(db, project, path, kind, path.name)
        return assets

    @staticmethod
    def shot_directory(root):
        """Keep a failed submission and resume pending submissions by their original ID."""
        dest = root
        attempt = 1
        while dest.is_dir():
            records = (json.loads(p.read_text(encoding="utf-8")) for p in dest.glob("*-job.json"))
            if not any(record.get("state") in {"failed", "rejected"} for record in records):
                break
            attempt += 1
            dest = root / f"attempt-{attempt:02}"
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    async def prepare_storyboard_frames(self, project, job, plan, snapshot, output):
        """Make a resumable set of linked opening images for this approved production."""
        from . import first_frame_editor, first_frame_ming

        shots = plan["shots"]
        selected = snapshot.setdefault("selected_frames", {})
        if "opening_schedule" not in snapshot:
            snapshot["opening_schedule"] = list(storyboard_frames.preparation_order(shots, selected))
            with self.db() as db:
                db.execute("UPDATE jobs SET snapshot=? WHERE project=? AND id=?", (encode(snapshot), project, job))
        for index, parent in snapshot["opening_schedule"]:
            if str(index) in selected:
                continue
            folder = output / "opening-frames" / f"{index:02}"
            folder.mkdir(parents=True, exist_ok=True)
            refs = plan.get("references", {})
            notes = plan.get("creator_notes") or snapshot.get("creator_notes", [])
            aspect = snapshot["preferences"].get("aspect_ratio", "竖屏")
            prompt = storyboard_frames.opening_instruction(shots, index, parent, refs, notes, aspect)
            reflection = storyboard_frames.reflection_requirement(shots,index,notes,master=parent is None)
            source = selected[str(parent)] if parent else None
            with self.db() as db:
                if source is None and index == 1 and snapshot.get("reference_id"):
                    asset = db.execute("SELECT id,sha256,name FROM assets WHERE project=? AND id=?",
                                       (project, snapshot["reference_id"])).fetchone()
                    if not asset:
                        raise FileNotFoundError("采用的参考图无法读取。")
                    source = {"kind": "upload", "image": dict(asset)}
                reference = self.frame_asset_path(db, project, source["image"]) if source else None
            def progress(message):
                self.phase(project, "rendering", f"正在准备第 {index}/{len(shots)} 镜首帧 · {message}")
            reused = bool(reference and storyboard_frames.return_to_seated_wide(shots,index,parent))
            if reused:
                # This is a return to the established camera. The subject is
                # still seated here; standing and leaving belong to the video.
                path = reference
                with self.db() as db:
                    original = next(v for v in frames.versions(db,project)
                                    if v["shot"]==parent and v["version"]==source["version"]
                                    and v["image"]["sha256"]==source["image"]["sha256"])
                model = original["model"]
                prompt = "回到同场景宽景：沿用该机位人物仍坐在原位的开场。"
            elif reference:
                expected = storyboard_frames.gaze_requirement(shots, index, parent)
                if expected:
                    from . import gaze_pose
                    path = await asyncio.to_thread(gaze_pose.edit, reference, prompt, folder, progress, expected)
                elif reflection:
                    from . import reflection as glass
                    path = await asyncio.to_thread(glass.edit, reference, prompt, folder, progress, reflection)
                else:
                    path = await asyncio.to_thread(first_frame_editor.edit, reference, prompt, folder, progress)
                origin_model=json.loads((path.parent/"receipt.json").read_bytes()).get("model") if expected else ""
                model = "h3-pose-reference" if origin_model=="MiniMax H3 pose reference" else "h3-image"
            else:
                wide = aspect == "横屏"
                w, h = (1024, 768) if wide else (768, 1024)
                _, expected_side = storyboard_frames.handle_direction(notes, shots[index-1].get("confirmed_shot", ""))
                path = await asyncio.to_thread(first_frame_ming.scene_reference, prompt, folder, progress, width=w, height=h,
                                               expected_side=expected_side, prop=refs.get("prop", ""),
                                               **({"reflection":reflection} if reflection else {}))
                model = "ming"
            path = Path(path).resolve()
            if not reused:
                path.relative_to(folder.resolve())
            with Image.open(path) as im:
                if im.format != "PNG" or getattr(im, "is_animated", False):
                    raise ValueError("镜头开场图需要单张 PNG。")
                im.verify()
            with self.db() as db:
                current = frames.versions(db, project)
                number = max((v["version"] for v in current if v["shot"] == index), default=0) + 1
                image = source["image"] if reused else self.register(db, project, path, "frame_image", path.name)
                item = dict(shot=index, version=number, image=image, model=model, instruction=prompt,
                            source=source, job=job, selected=False, origin="production_plan", reused=reused)
                text = f"第 {index} 镜沿用第 {parent} 镜的坐姿开场。" if reused else f"第 {index} 镜开场图已生成。"
                if (folder/"gaze-checks.json").is_file():
                    item["gaze_checks"] = json.loads((folder/"gaze-checks.json").read_bytes())
                if (folder/"reflection-checks.json").is_file():
                    item["reflection_checks"] = json.loads((folder/"reflection-checks.json").read_bytes())
                note(db, project, "assistant", text, "frame_candidate", item)
                note(db, project, "assistant", f"按本次拍摄安排采用第 {index} 镜首帧第 {number} 版。",
                     "frame_selected", dict(item, selected=True))
                selected[str(index)] = dict(kind="candidate", shot=index, version=number, image=image)
                db.execute("UPDATE jobs SET snapshot=? WHERE project=? AND id=?", (encode(snapshot), project, job))

    @staticmethod
    def confirmed_end_pose(db, project, index, shots, bindings):
        """Use a sibling confirmed pose only for the same prop setup and an explicit held end state."""
        opening = shots[index - 1]
        if storyboard_frames.reaction(opening):
            other, role = index + 1, "reaction"
        elif storyboard_frames.lift_and_return(opening) and "松" in opening.get("confirmed_shot", ""):
            other, role = index - 1, "released_prop"
        else:
            other, role = index + 1, "match_cut"
        pose = bindings.get(str(other))
        if not pose or not (1 <= other <= len(shots)):
            return None
        neighbor = shots[other - 1]
        if not storyboard_frames.same_scene(opening, neighbor):
            return None
        if role != "match_cut":
            size = storyboard_frames.framing_family(opening)
            if size is None or size != storyboard_frames.framing_family(neighbor):
                return None
        else:
            # A fresh camera label in the generated plan can disagree with the
            # actual approved pixels. Respect explicit creator framing, then
            # let the renderer compare the geometry of the bound images.
            explicit = [storyboard_frames.framing_family({"confirmed_shot": s.get("confirmed_shot", "")})
                        for s in (opening, neighbor)]
            if all(explicit) and explicit[0] != explicit[1]:
                return None
        if role == "released_prop" and not re.search(r"双手不碰|手.{0,6}(?:不触|不碰|远离)", neighbor.get("confirmed_shot", "")):
            return None
        # A cut-derived opening uses actual preceding video pixels. Resolve the
        # original planned image only for checking this pair's edit ancestry.
        current = bindings[str(index)]
        current = current.get("planned",current) if current.get("cut_frame") else current
        pose = pose.get("planned",pose) if pose.get("cut_frame") else pose
        child, parent = (pose,current) if role == "match_cut" else (
            (current,pose) if role == "reaction" else (pose,current))
        versions = frames.versions(db, project)
        selected = next((v for v in versions if v["shot"] == child["shot"] and v["version"] == child["version"]), {})
        if selected.get("reused"):
            return None
        source = (selected.get("source") or {}).get("image", {})
        if source.get("id") == parent["image"]["id"] and source.get("sha256") == parent["image"]["sha256"]:
            return pose, role
        return None

    async def bind_cut_frame(self, project, job, plan, snapshot, output, index, prior, opening, planned):
        """Carry a real visible cut endpoint forward only for a system-prepared camera match."""
        from . import cut_continuity
        folder = output / "opening-frames" / f"cut-{index:02}"
        path = await asyncio.to_thread(cut_continuity.extract, plan, index, prior, opening, planned, folder)
        if path is None:
            return None
        detail = json.loads((folder / "receipt.json").read_bytes())
        with self.db() as db:
            current=frames.versions(db,project)
            number=max((f["version"] for f in current if f["shot"]==index),default=0)+1
            image=self.register(db,project,path,"frame_image",path.name)
            previous=snapshot["selected_frames"][str(index)]
            item=dict(shot=index,version=number,image=image,model="H3-cut-frame",selected=False,job=job,
                      instruction=f"从第 {index-1} 镜实际选段的第 {detail['frame_index']+1} 帧继续",
                      origin="previous_shot",source=previous,source_video_sha256=detail["source_sha256"])
            note(db,project,"assistant",f"第 {index} 镜衔接帧已保存。","frame_candidate",item)
            note(db,project,"assistant",f"第 {index} 镜沿用上一镜的实际剪出姿态。","frame_selected",dict(item,selected=True))
            binding=dict(kind="candidate",shot=index,version=number,image=image,cut_frame=True,planned=previous)
            if detail.get("camera_continuation"):
                binding["camera_continuation"]=detail["camera_continuation"]
            snapshot["selected_frames"][str(index)]=binding
            db.execute("UPDATE jobs SET snapshot=? WHERE project=? AND id=?",(encode(snapshot),project,job))
        return binding

    async def rough_cut(self, project, job, plan, snapshot, output, uploaded):
        from . import editing, media

        shots = plan["shots"]
        sources, rendered, anchors = [], [], {}
        prefs = snapshot["preferences"]
        previous_segment = None
        previous_setting = None
        if snapshot.get("prepare_storyboard_frames") and not snapshot.get("source_job"):
            await self.prepare_storyboard_frames(project, job, plan, snapshot, output)
        originals = {}
        with self.db() as db:
            rows = db.execute(
                "SELECT payload FROM messages WHERE project=? AND kind='shot_ready' AND json_extract(payload,'$.job')=?",
                (project, job),
            )
            committed = {}
            for (raw,) in rows:
                item = json.loads(raw)
                committed[item["index"]] = item
        if snapshot.get("source_job"):
            with self.db() as db:
                row = db.execute(
                    "SELECT payload FROM messages WHERE project=? AND kind='video' AND json_extract(payload,'$.job')=?",
                    (project, snapshot["source_job"]),
                ).fetchone()
                if not row:
                    raise ValueError("找不到本次补拍所采用的粗剪。")
                original_film = json.loads(row[0])
                originals = {item["index"]: item for item in original_film["shots"]}
        for index, entry in enumerate(shots, 1):
            label = f"第 {index}/{len(shots)} 镜「{entry['title']}」"
            roles = entry["reference_roles"]
            shared = plan["references"]
            shot = dict(entry, id=f"{index:02}", sequence_index=index, sequence_length=len(shots),
                        references=shared, shared_appearance="。".join(shared[r] for r in roles if shared.get(r)),
                        aspect_ratio=prefs.get("aspect_ratio", "竖屏"), first_frame_prompt=entry["visual_prompt"],
                        video_prompt=entry["motion_prompt"])
            subjects = [r for r in ("character", "prop") if r in roles]
            reference = next((anchors[r] for r in subjects if r in anchors), None)
            if index == 1:
                reference = uploaded
            same_scene = previous_segment == entry["segment_index"] or (
                previous_setting and previous_setting == entry.get("setting"))
            previous = sources[-1] if reference and same_scene and sources else None
            binding = snapshot.get("selected_frames", {}).get(str(index))
            def progress(msg, label=label):
                self.phase(project, "rendering", label + " · " + msg)
            reuse = bool(originals) and index not in snapshot["pickup_indices"]
            saved = committed.get(index)
            if saved or reuse:
                progress("正在核对沿用的源片和首帧")
                original = saved or originals[index]
                with self.db() as db:
                    paths = {kind: self.verified_asset_path(db, project, original[kind], label + "已保存的素材")
                             for kind in ("video", "first_frame", "reference", "receipt", "model_first_frame")
                             if kind in original}
                frame, video = paths["first_frame"], paths["video"]
            else:
                if binding:
                    with self.db() as db:
                        reference = self.frame_asset_path(db, project, binding["image"])
                    automatic = any(row[0] == index for row in snapshot.get("opening_schedule", []))
                    if index > 1 and same_scene and automatic and not originals and not binding.get("cut_frame"):
                        with self.db() as db:
                            prior_opening=self.frame_asset_path(db,project,rendered[-1]["first_frame"])
                        cut_binding=await self.bind_cut_frame(project,job,plan,snapshot,output,index,sources[-1],prior_opening,reference)
                        if cut_binding:
                            binding=cut_binding
                            with self.db() as db:
                                reference=self.frame_asset_path(db,project,binding["image"])
                    shot["selected_frame"] = binding
                    if snapshot.get("video_model") == "auto":
                        shot["video_model"] = "h3"
                    previous = None
                dest = self.shot_directory(output / "shots" / f"{index:02}")
                render_options = {"previous_video": previous}
                replacing = snapshot.get("replaced_opening") == index
                if binding and shot.get("video_model") == "h3" and not replacing:
                    with self.db() as db:
                        end_pose = self.confirmed_end_pose(db, project, index, shots, snapshot["selected_frames"])
                        if end_pose:
                            pose, role = end_pose
                            render_options["reaction_end_reference"] = self.frame_asset_path(db, project, pose["image"])
                            shot.update(reaction_end_frame=pose, end_pose_role=role)
                if snapshot.get("targeted_retake") and not replacing:
                    original = originals[index]["video"]
                    with self.db() as db:
                        asset = db.execute("SELECT path,sha256 FROM assets WHERE project=? AND id=?",
                                           (project, original["id"])).fetchone()
                    if not asset or original["sha256"] != asset["sha256"]:
                        raise ValueError(f"{label}原版视频登记不符。")
                    source = self.home / "projects" / project / asset["path"]
                    with source.open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != original["sha256"]:
                            raise ValueError(f"{label}原版源片校验失败。")
                    render_options["retake_source"] = source
                    shot["retake_instruction"] = snapshot["pickup_note"]
                    cut = original_film["cuts"][index-1]
                    shot["retake_range"] = [cut["in_frame"], cut["out_frame_exclusive"]]
                elif originals and entry.get("reuse_first_beat") and not replacing:
                    with self.db() as db:
                        asset = db.execute("SELECT path FROM assets WHERE project=? AND id=?",
                                           (project, originals[index]["receipt"]["id"])).fetchone()
                    render_options["reuse_first_beat_from"] = (self.home / "projects" / project / asset["path"]).parent
                if plan.get("horizontal_flip"):
                    for key in ("i2v_motion_prompt", "i2v_opening_direction"):
                        if shot.get(key):
                            shot[key] = media._mirror_directions(shot[key])
                    if shot.get("i2v_beat_prompts"):
                        shot["i2v_beat_prompts"] = [media._mirror_directions(t) for t in shot["i2v_beat_prompts"]]
                progress("正在准备素材")
                try:
                    files = await asyncio.to_thread(media.render, shot, dest, reference, progress, **render_options)
                except Exception as exc:
                    raise RuntimeError(f"{label}：{exc}") from exc
                frame, video = dest / files["first_frame"], dest / files["video"]
            for role in subjects:
                anchors.setdefault(role, frame)
            sources.append(video)
            previous_segment = entry["segment_index"]
            previous_setting = entry.get("setting")
            item = saved
            if not saved:
                with self.db() as db:
                    if reuse:
                        item = dict(original, job=job, source_job=snapshot["source_job"])
                    else:
                        item = dict(self.media_assets(db, project, dest, files), title=entry["title"],
                                    index=index, job=job, start_state=entry["start_state"], end_state=entry["end_state"])
                    note(db, project, "assistant", label + ("沿用上一版源片。" if reuse else "的源片已保存。"),
                         "shot_ready", item)
            rendered.append(item)

        self.phase(project, "rendering", "正在按分镜剪辑、处理声音和制作封面")
        edit_options = dict(title=plan["title"], sound=prefs.get("sound", "环境声"),
                            progress=lambda msg: self.phase(project, "rendering", msg))
        if snapshot.get("targeted_retake"):
            result = await asyncio.to_thread(editing.assemble_revision, plan, sources, output,
                                             source_dir=output.parent / snapshot["source_job"],
                                             changed_indices=snapshot["pickup_indices"], **edit_options)
        else:
            result = await asyncio.to_thread(editing.assemble, plan, sources, output, **edit_options)
        edit = json.loads((output / result["receipt"]).read_text(encoding="utf-8"))
        files = {"video": result["video"], "cover": result["cover"], "title_file": result["title"],
                 "receipt": result["receipt"]}
        return files, dict(job=job, title=plan["title"], shots=rendered, cuts=edit["shots"],
                           reference=rendered[0]["reference"], first_frame=rendered[0]["first_frame"])

    async def produce(self, project, job, snapshot):
        root = self.home / "projects" / project
        output = root / "productions" / job
        ref = None
        film = snapshot.get("mode") == "rough_cut"
        try:
            from . import planner

            async with self.gpu:
                direct = snapshot.get("mode") == "frame_motion"
                self.phase(project, "planning", "正在核对选定的首帧和动作要求" if direct else "正在编写剧本、划分段落和设计镜头")
                with self.db() as db:
                    stored = db.execute(
                        "SELECT plan FROM jobs WHERE id=?", (job,)
                    ).fetchone()["plan"]
                if stored:
                    plan = json.loads(stored)
                elif direct:
                    action = snapshot["instruction"]
                    title = f"第 {snapshot['shot']} 镜"
                    plan = {"title": title, "script": action, "segments": [],
                            "shots": [{"title": title, "visual_prompt": action, "motion_prompt": action,
                                       "action": action, "selected_frame": snapshot["selected_frame"]}]}
                elif snapshot.get("source_job"):
                    with self.db() as db:
                        origin = db.execute("SELECT plan FROM jobs WHERE project=? AND id=? AND state='complete'",
                                            (project, snapshot["source_job"])).fetchone()
                    if not origin:
                        raise ValueError("找不到本次补拍的原始分镜。")
                    plan = json.loads(origin["plan"])
                    if snapshot.get("prop_match"):
                        plan["prop_match"] = snapshot["prop_match"]
                    if re.search(r"全片(?:统一)?(?:水平)?镜像构图", snapshot.get("pickup_note", "")):
                        plan["horizontal_flip"] = True
                    for i in snapshot["pickup_indices"]:
                        self.phase(project, "planning", f"正在按已确认的动作准备第 {i} 镜补拍")
                        candidate = plan["shots"][i - 1]
                        if snapshot.get("replaced_opening") == i:
                            # Rebuild the requested shot from the newly approved pixels,
                            # without transferring motion guides from the discarded actor.
                            for key in ("pickup_note", "pickup_index", "retake_instruction", "reuse_first_beat",
                                        "mirror_handedness", "return_to_opening", "i2v_opening_direction",
                                        "i2v_motion_prompt", "i2v_beat_prompts", "i2v_prompt_source"):
                                candidate.pop(key, None)
                            candidate["start_state"] = "使用本镜新确认的首帧"
                            candidate["visual_prompt"] = candidate["start_state"]
                            candidate["motion_prompt"] = candidate.get("confirmed_shot") or snapshot["shots"][i - 1]
                            continue
                        candidate["pickup_note"] = snapshot.get("pickup_note", "")
                        candidate["pickup_index"] = i
                        if snapshot.get("targeted_retake"):
                            planner.revise_shot_action(plan, i, candidate["pickup_note"])
                        else:
                            candidate.pop("retake_instruction", None)
                        candidate.update(await asyncio.to_thread(planner.action_prompt, candidate))
                        instruction = candidate.get("i2v_prompt_source", {}).get("scoped_pickup", "")
                        candidate["reuse_first_beat"] = bool(len(candidate.get("motion_beats", [])) == 2 and
                            re.search(r"(?:沿用|复用|保留)(?:原来的|原有的|原)?第一段", instruction))
                        if re.search(r"左右手(?:颠倒|拍反|反了|错了)|用错了?手|镜像校正", instruction):
                            candidate["mirror_handedness"] = True
                        if len(candidate.get("motion_beats", [])) == 2 and re.search(
                            r"(?:回到|恢复到|放回)(?:本镜|这一镜|该镜)?(?:的)?(?:开场|首帧)(?:时)?(?:的)?(?:位置|状态|姿势)", instruction
                        ):
                            candidate["return_to_opening"] = True
                else:
                    plan = await asyncio.to_thread(
                        planner.plan,
                        snapshot["outline"],
                        snapshot["shots"],
                        snapshot["preferences"],
                        creator_notes=snapshot.get("creator_notes", []),
                        **({"rough_cut": True, "has_confirmed_frame": bool(snapshot.get("selected_frames"))}
                           if film else {}),
                    )
                shots = plan["shots"]
                if not shots:
                    raise ValueError("本地编剧没有返回可制作的镜头。")
                model = snapshot.get("video_model", "wan")
                for entry in shots:
                    if model != "auto":
                        entry["video_model"] = model
                if not stored and len(shots) == 1:
                    trial = compat07.requested_trial(snapshot)
                    if trial:
                        shots[0]["compat_trial"] = trial
                shot = dict(shots[0])
                if not film and snapshot.get("selected_frame"):
                    shot["selected_frame"] = snapshot["selected_frame"]
                    if model == "auto":
                        shot["video_model"] = "h3"
                shot.update(
                    id="01",
                    prompt=shot["visual_prompt"],
                    first_frame_prompt=shot["visual_prompt"],
                    video_prompt=shot["motion_prompt"],
                    aspect_ratio=snapshot["preferences"].get("aspect_ratio", "竖屏"),
                )
                output.mkdir(parents=True, exist_ok=True)
                write_json(output / "plan.json", plan)
                with self.db() as db:
                    db.execute("UPDATE jobs SET plan=? WHERE id=?", (encode(plan), job))
                    if not stored:
                        if not direct:
                            db.execute(
                                "UPDATE projects SET title=? WHERE id=?",
                                ((plan["title"] if film else shot["title"])[:42], project),
                            )
                        note(
                            db,
                            project,
                            "assistant",
                            (f"已绑定{shot['title']}首帧第 {snapshot['selected_frame']['version']} 版，开始拍动。" if direct
                             else f"已写好 {len(shots)} 镜分镜，开始逐镜拍摄。" if film else f"分镜已写好，先拍第一镜「{shot['title']}」。"),
                            "plan",
                            {
                                "script": plan["script"],
                                "segments": plan["segments"],
                                "shots": shots,
                            },
                        )
                    if snapshot["reference_id"]:
                        asset = db.execute(
                            "SELECT path,sha256 FROM assets WHERE project=? AND id=?",
                            (project, snapshot["reference_id"]),
                        ).fetchone()
                        if asset is None:
                            raise FileNotFoundError("采用的参考图无法读取。")
                        ref = root / asset["path"]
                        with ref.open("rb") as source:
                            if (
                                hashlib.file_digest(source, "sha256").hexdigest()
                                != asset["sha256"]
                            ):
                                raise ValueError(
                                    "采用的参考图文件已改变，请重新上传你要使用的版本。"
                                )
                if not stored:
                    await asyncio.to_thread(self.checkpoint, "确认方案与分镜", job)
                if film:
                    files, payload = await self.rough_cut(project, job, plan, snapshot, output, ref)
                    prefix = ("补拍后的" if snapshot.get("pickup_indices") else "重剪后的") if snapshot.get("source_job") else ""
                    message = f"《{plan['title']}》{prefix} {len(shots)} 镜粗剪已完成。"
                else:
                    from . import media

                    if trial := compat07.trial_spec(shot):
                        self.phase(project, "rendering", f"6 GB 试拍，按自检规格制作 {trial[2]} 帧的 H3 短镜头")
                    else:
                        self.phase(project, "rendering", "准备镜头参考图")
                    files = await asyncio.to_thread(
                        media.render, shot, output, ref, lambda msg: self.phase(project, "rendering", msg),
                    )
                    payload = dict(job=job, title=shot["title"])
                    if snapshot.get("selected_frame"):
                        payload["selected_frame"] = snapshot["selected_frame"]
                    message = (f"{shot['title']}已用首帧第 {snapshot['selected_frame']['version']} 版拍动。"
                               if snapshot.get("selected_frame") else f"第一镜「{shot['title']}」已完成。")
                    if trial:
                        message += f" 6 GB 试拍共 {trial[2]} 帧，24 帧/秒。"
                with self.db() as db:
                    payload.update(self.media_assets(db, project, output, files))
                    production = dict(production_context(db, project), job=job,
                                      film_version=len(film_versions(db, project)) + 1)
                    payload["production"] = production
                    if snapshot.get("source_production"):
                        payload["source_production"] = snapshot["source_production"]
                    write_json(output / "release-receipt.json", {
                        "production": production, "submitted_with": snapshot.get("submitted_with"),
                        "source_production": snapshot.get("source_production"),
                        "changed_shots": snapshot.get("pickup_indices", []),
                        "sha256": {k: payload[k]["sha256"] for k in files},
                    })
                    if snapshot.get("targeted_retake"):
                        payload["candidate"] = True
                        message += "这是新候选，可以比较两版、采用或单独导出。"
                    note(db, project, "assistant", message, "video", payload)
                    db.execute("UPDATE jobs SET state='complete' WHERE id=?", (job,))
                    db.execute(
                        "UPDATE projects SET status='completed',phase='',updated=? WHERE id=?",
                        (stamp(), project),
                    )
                point = await asyncio.to_thread(self.checkpoint, "制作版本完成", job)
                if point is None:
                    with self.db() as db:
                        note(
                            db,
                            project,
                            "assistant",
                            "视频已保存，但本次恢复点创建失败。请在「工作区恢复」查看原因并重试。",
                            "error",
                        )
        except Exception as exc:
            logging.exception("Production failed")
            reason = str(exc)[:700] or type(exc).__name__
            with self.db() as db:
                db.execute(
                    "UPDATE jobs SET state='failed',error=? WHERE id=?", (reason, job)
                )
                db.execute(
                    "UPDATE projects SET status='failed',phase=?,updated=? WHERE id=?",
                    (reason, stamp(), project),
                )
                note(db, project, "assistant", ("粗剪未完成。" if film else "这一镜未完成。") + reason, "error")

    async def upload(self, request):
        with self.db() as db:
            p = self.project(request, db)
            if p["status"] in BUSY:
                raise web.HTTPConflict(text="正在制作，请稍后再替换参考图。")
        body = await request.read()
        try:
            with Image.open(io.BytesIO(body)) as img:
                if (
                    img.format not in {"JPEG", "PNG", "WEBP"}
                    or img.width * img.height > 36_000_000
                ):
                    raise ValueError()
                ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[img.format]
                img.verify()
        except (
            OSError,
            ValueError,
            UnidentifiedImageError,
            Image.DecompressionBombError,
        ):
            raise web.HTTPBadRequest(
                text="请使用可读取的 JPG、PNG 或 WebP 图片，最多 3600 万像素。"
            )
        project = p["id"]
        folder = self.home / "projects" / project / "references"
        with self.db() as db:
            p = self.project(request, db)
            if p["status"] in BUSY:
                raise web.HTTPConflict(text="当前制作已开始，请在结束后替换参考图。")
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (uid() + "." + ext)
            path.write_bytes(body)
            asset = self.register(db, project, path, "upload", "用户参考图")
            db.execute(
                "UPDATE projects SET reference_id=?,updated=?,status=CASE WHEN status IN ('failed','completed') AND outline<>'' THEN 'awaiting' ELSE status END WHERE id=?",
                (asset["id"], stamp(), project),
            )
            note(db, project, "user", "采用这张参考图。", "reference", asset)
        return web.json_response(asset, status=201)

    async def asset(self, request):
        with self.db() as db:
            p = self.project(request, db)
            row = db.execute(
                "SELECT path FROM assets WHERE project=? AND id=?",
                (p["id"], request.match_info["aid"]),
            ).fetchone()
        if row is None:
            raise web.HTTPNotFound()
        try:
            path = publishing.project_path(self.home, p["id"], row["path"])
        except (ValueError, OSError) as exc:
            raise web.HTTPNotFound(text="无法确认素材位置。") from exc
        if not path.is_file():
            raise web.HTTPNotFound(text="本地素材文件已移走。")
        return web.FileResponse(path, headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})

    def application(self, restart=None, *, release_session=None):
        app = web.Application(middlewares=[local_api], client_max_size=20 * 1024**2)
        attach_favicon(app)
        release = release_session or ReleaseSession(self.home, self.wid, workspace=self)
        release.attach(app)
        if self.selfcheck:
            async def selfcheck_video(request):
                with self.db() as db:
                    self.terms.require(self.profile(request, db))
                return web.FileResponse(self.selfcheck, headers={"Cache-Control": "private, no-store"})

            app.router.add_get("/api/selfcheck/shot.mp4", selfcheck_video)
        recovery_page = recovery_web.attach(
            app, self.recovery, self.home, self.wid, workspace=self, restart=restart
        )

        async def page(request):
            name = request.match_info.get("file", "index.html")
            if name == "index.html" and not release.retired:
                try:
                    with self.db():
                        pass
                except RecoveryError:
                    return await recovery_page(request)
            if name not in {"index.html", "styles.css", "app.js"}:
                raise web.HTTPNotFound()
            return web.FileResponse(
                STATIC / name, headers={"Cache-Control": "no-cache"}
            )

        app.add_routes(
            [
                web.get("/", page),
                web.get("/ui/{file}", page),
                web.get("/api/profiles", self.profiles),
                web.post("/api/profiles", self.switch_profile),
                web.get(r"/api/terms/{model:h3|image}", self.terms.document),
                web.post("/api/terms", self.update_terms),
                web.get("/api/projects", self.projects),
                web.post("/api/projects", self.projects),
                web.get("/api/projects/{pid}", self.get_project),
                web.post(r"/api/projects/{pid}/exports/{mid:\d+}/"
                         r"{action:assist|paths|save-copy|open-folder|open-upload|open-douyin}", self.publish_assist),
                web.post("/api/projects/{pid}/messages", self.message),
                web.post("/api/projects/{pid}/reference", self.upload),
                web.get("/api/projects/{pid}/assets/{aid}", self.asset),
            ]
        )
        return app


@contextmanager
def owner_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as owner:
        if owner.tell() == 0:
            owner.write(b"0")
            owner.flush()
        owner.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit(
                "此本地工作区已有工作台在运行。请回到已打开的工作台。"
            ) from exc
        yield


def main():
    arg = argparse.ArgumentParser(description="VIDEOENGINE 本地对话工作台")
    arg.add_argument("--port", type=int, default=8190)
    arg.add_argument("--data", type=Path)
    arg.add_argument("--recovery-dir", type=Path, help="独立的恢复记录与快照目录")
    arg.add_argument("--open", action="store_true", help="在默认浏览器打开本地网页")
    opts = arg.parse_args()
    logging.basicConfig(level=logging.INFO)
    requested = opts.data.resolve() if opts.data else None
    directory = opts.recovery_dir or (
        requested.with_name(requested.name + ".recovery")
        if requested
        else Path.home() / ".videoengine-recovery"
    )
    store = Recovery(directory)
    while True:
        with ExitStack() as locks:
            locks.enter_context(owner_lock(store.root / "instance.lock"))
            switched = False

            def restart():
                nonlocal switched
                switched = True

                def stop():
                    raise web.GracefulExit()

                asyncio.get_running_loop().call_later(0.35, stop)

            home = requested or DEFAULT_HOME
            wid = None
            try:
                active = store.active()
                home = Path(active["home"]) if active else requested or workspace_home()
                wid = active["id"] if active else None
                if not active and store.known_ids():
                    ids = store.known_ids()
                    wid = ids[0] if len(ids) == 1 else None
                    raise RecoveryError("已有恢复点，但上次工作区的位置记录缺失。请核对原目录或还原副本。")
                # Protect inspection and any confirmed schema transition with the same lease.
                if home.is_dir():
                    locks.enter_context(owner_lock(home / "workspace.lock"))
                    store.preflight(home, wid)
                else:
                    store.preflight(home, wid)
                    locks.enter_context(owner_lock(home / "workspace.lock"))
                workspace = Workspace(home, store)
                session = ReleaseSession(home, workspace.wid, workspace=workspace,
                                         requested=requested, release_locks=locks.close)
                app = workspace.application(restart, release_session=session)
            except (RecoveryError, sqlite3.Error, OSError) as exc:
                ids = store.known_ids()
                wid = getattr(exc, "wid", None) or wid
                if wid is None and len(ids) == 1:
                    wid = ids[0]
                logging.error("Workspace recovery: %s", exc)
                app = web.Application(middlewares=[local_api])
                attach_favicon(app)
                ReleaseSession(home, wid, requested=requested, release_locks=locks.close).attach(app)
                recovery_web.attach(app, store, home, wid, problem=exc, restart=restart)
            if opts.open:
                async def open_browser(_app):
                    asyncio.get_running_loop().call_later(
                        0.5, webbrowser.open, f"http://127.0.0.1:{opts.port}/"
                    )
                app.on_startup.append(open_browser)
                opts.open = False
            web.run_app(app, host="127.0.0.1", port=opts.port, access_log=None)
            if not switched:
                break


if __name__ == "__main__":
    main()
