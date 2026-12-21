"""Workspace identity and versioned local recovery points."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import uuid


DB = "workspace.sqlite3"
MARK = "workspace-id.json"
CORE = {"projects", "messages", "profiles", "jobs", "assets"}
SCHEMA = 1


class RecoveryError(Exception):
    pass


class MigrationRequired(RecoveryError):
    def __init__(self, wid, titles):
        self.wid = wid
        self.titles = titles
        super().__init__("此工作区采用旧格式，需要确认迁移。")


class NewerFormat(RecoveryError):
    def __init__(self, schema):
        self.schema = schema
        super().__init__(f"此工作区使用格式 {schema}，本程序最高支持格式 {SCHEMA}。")


def check_format(schema):
    if type(schema) is not int or schema < 0:
        raise RecoveryError("工作区版本无法识别。")
    if schema > SCHEMA:
        raise NewerFormat(schema)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise RecoveryError(f"无法读取恢复记录 {path}：{exc}") from exc


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise RecoveryError("工作区身份记录无效。")
    return value


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise RecoveryError(f"无效的恢复文件路径：{relative}")
    return path


def connect(home, mode):
    return sqlite3.connect(
        (home / DB).resolve().as_uri() + "?mode=" + mode, uri=True, timeout=15
    )


def inspect_db(home, expected=None):
    if not (home / DB).is_file():
        raise RecoveryError(f"在已记录的位置找不到项目数据库：{home / DB}")
    try:
        with closing(connect(home, "ro")) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RecoveryError("项目数据库完整性检查失败。")
            names = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not CORE <= names:
                raise RecoveryError("数据库缺少工作台项目表。")
            identity = None
            if "workspace_identity" in names:
                record = db.execute(
                    "SELECT id, schema_version FROM workspace_identity WHERE singleton=1"
                ).fetchone()
                if not record:
                    raise RecoveryError("工作区版本无法识别。")
                check_format(record[1])
                identity = identifier(record[0])
            if expected and identity != expected:
                raise RecoveryError("此数据库与上次打开的工作区身份不符。")
            return identity
    except sqlite3.Error as exc:
        raise RecoveryError(f"项目数据库无法读取：{exc}") from exc


def set_identity(db, wid, version=None):
    version = SCHEMA if version is None else version
    db.execute(
        "CREATE TABLE IF NOT EXISTS workspace_identity(singleton INTEGER PRIMARY KEY CHECK(singleton=1),id TEXT NOT NULL,schema_version INTEGER NOT NULL)"
    )
    db.execute("INSERT OR IGNORE INTO workspace_identity VALUES(1,?,?)", (wid, version))
    existing = db.execute("SELECT id,schema_version FROM workspace_identity WHERE singleton=1").fetchone()
    if existing[0] != wid:
        raise RecoveryError("工作区身份发生变化。")
    check_format(existing[1])
    db.execute(
        "UPDATE workspace_identity SET schema_version=? WHERE singleton=1", (version,)
    )


class Recovery:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.registry = self.root / "active.json"
        self.last_error = None

    def active(self):
        if not self.registry.exists():
            return None
        record = read_json(self.registry)
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("home"), str)
            or not Path(record["home"]).is_absolute()
        ):
            raise RecoveryError("上次工作区的位置记录无效。")
        identifier(record.get("id"))
        return record

    def known_ids(self):
        points = self.root / "points"
        return (
            sorted(
                p.name
                for p in points.iterdir()
                if p.is_dir()
                and re.fullmatch("[0-9a-f]{32}", p.name)
                and self.points(p.name)
            )
            if points.is_dir()
            else []
        )

    def select(self, home, wid):
        write_json(self.registry, {"id": identifier(wid), "home": str(home.resolve())})

    def preflight(self, home, expected=None, *, verify_assets=False):
        home = home.resolve()
        if home.is_relative_to(self.root) or self.root.is_relative_to(home):
            raise RecoveryError("工作区与恢复目录必须分开存放。")
        marker = home / MARK
        mark = read_json(marker) if marker.is_file() else {}
        if not isinstance(mark, dict):
            raise RecoveryError("工作区身份文件无效。")
        marked = identifier(mark.get("id")) if marker.is_file() else None
        if expected and marked and expected != marked:
            raise RecoveryError("该路径指向另一个工作区。")
        if (home / DB).exists() or expected or marked:
            found = inspect_db(home, expected or marked)
            with closing(connect(home, "ro")) as db:
                kind = "existing" if found else "upgrade"
                if (
                    found
                    and db.execute(
                        "SELECT schema_version FROM workspace_identity"
                    ).fetchone()[0]
                    < SCHEMA
                ):
                    kind = "upgrade"
                if db.execute("SELECT 1 FROM projects LIMIT 1").fetchone() is None:
                    project_files = home / "projects"
                    points = self.points(found) if found else []
                    if (project_files.is_dir() and any(project_files.iterdir())) or (
                        points
                        and self.manifest(found, points[0])[1]["counts"]["projects"]
                    ):
                        raise RecoveryError(
                            "项目表为空，但历史恢复点或制作目录中有项目记录。"
                        )
                for project, name, sha in db.execute(
                    "SELECT DISTINCT project,path,sha256 FROM assets"
                ):
                    rel = Path("projects") / project / name
                    file = inside(home, rel)
                    if not file.is_file():
                        raise RecoveryError(f"已登记的项目素材缺失：{rel}")
                    if verify_assets and digest(file) != sha:
                        raise RecoveryError(f"已登记的项目素材校验失败：{rel}")
            return found or uuid.uuid4().hex, kind
        if home.exists() and any(f.name != "workspace.lock" for f in home.iterdir()):
            raise RecoveryError(f"目录中有现存文件却没有项目数据库：{home}")
        return uuid.uuid4().hex, "new"

    def points(self, wid):
        folder = self.root / "points" / identifier(wid)
        if not folder.is_dir():
            return []
        return sorted(
            [
                p.name
                for p in folder.iterdir()
                if not p.name.startswith(".") and (p / "manifest.json").is_file()
            ],
            reverse=True,
        )

    def migrate(self, home, wid):
        """Called after confirmation, under the workspace owner lock."""
        from . import memory

        _, state = self.preflight(home, verify_assets=True)
        old_id = inspect_db(home)
        if state != "upgrade" or (old_id and old_id != wid):
            raise RecoveryError("工作区已变更，请重新打开并核对。")
        point = self.checkpoint(home, wid, "首次接管 · 结构升级前", legacy=True)
        try:
            with closing(connect(home, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                memory.init(db)
                set_identity(db, wid)
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise RecoveryError("迁移后发现无效的素材或工单关联。")
        except (sqlite3.Error, RecoveryError, OSError) as exc:
            raise RecoveryError(f"迁移未完成，已回滚。原数据与恢复点 {point['point']} 可用。{exc}") from exc
        return point

    def manifest(self, wid, point):
        if not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{8}", point):
            raise RecoveryError("无效的恢复点编号。")
        folder = self.root / "points" / identifier(wid) / point
        data = read_json(folder / "manifest.json")
        if not isinstance(data, dict) or data.get("workspace") != wid or data.get("point") != point:
            raise RecoveryError("恢复点身份不匹配。")
        # Invalid metadata must disable this one selection, not take down the
        # recovery screen or let a partially readable snapshot count as usable.
        try:
            datetime.fromisoformat(data["time"]).astimezone()
            count = data["counts"]["projects"]
            if (type(count) is not int or count < 0 or not isinstance(data["reason"], str)
                    or (data.get("version") is not None and not isinstance(data["version"], str))
                    or not re.fullmatch(r"[0-9a-f]{64}", data["db_sha256"])
                    or not isinstance(data["files"], dict)
                    or any(not name.startswith("projects/") or ".." in Path(name).parts
                           or not re.fullmatch(r"[0-9a-f]{64}", sha)
                           for name, sha in data["files"].items())):
                raise ValueError
        except (KeyError, ValueError, TypeError, OverflowError, OSError) as exc:
            raise RecoveryError("恢复点清单不完整或内容无效。") from exc
        return folder, data

    def contains_job(self, wid, point, job):
        try:
            folder, data = self.manifest(wid, point)
            if digest(folder / DB) != data["db_sha256"]:
                return False
            with closing(connect(folder, "ro")) as db:
                return bool(
                    db.execute(
                        "SELECT 1 FROM jobs WHERE id=? AND state='complete'", (job,)
                    ).fetchone()
                )
        except (RecoveryError, OSError, sqlite3.DatabaseError):
            # A verified current workspace will make a fresh protection point.
            return False

    def checkpoint(self, home, wid, reason, version=None, *, legacy=False):
        now = datetime.now(timezone.utc)
        point = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
        folder = self.root / "points" / identifier(wid)
        folder.mkdir(parents=True, exist_ok=True)
        blobs = self.root / "objects"
        blobs.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder, prefix=".building-") as tmp:
            stage = Path(tmp) / "data"
            stage.mkdir()
            with (
                closing(connect(home, "ro")) as source,
                closing(connect(stage, "rwc")) as db,
            ):
                source.backup(db)
                inspect_db(stage, None if legacy else wid)
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise RecoveryError("项目数据库存在无效关联。")
                counts = {
                    t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in sorted(CORE)
                }
                required = {}
                for project, name, sha in db.execute(
                    "SELECT project,path,sha256 FROM assets"
                ):
                    required[(Path("projects") / project / name).as_posix()] = sha
                files = set(required)
                # Snapshot the auxiliary plans, provider receipts and work-in-progress
                # files belonging to jobs present in the same SQLite snapshot.
                for project, job in db.execute("SELECT project,id FROM jobs"):
                    sub = inside(home, Path("projects") / project / "productions" / job)
                    if sub.exists():
                        files.update(
                            p.relative_to(home).as_posix()
                            for p in sub.rglob("*")
                            if p.is_file() and not p.name.endswith((".partial", ".tmp"))
                        )
            entries = {}
            for name in sorted(files):
                source = inside(home, name)
                if not source.is_file():
                    raise RecoveryError(f"缺少工作区文件：{name}")
                sha = digest(source)
                if name in required and sha != required[name]:
                    raise RecoveryError(f"素材内容与项目记录不符：{name}")
                obj = blobs / sha
                if not obj.exists() or digest(obj) != sha:
                    copy = Path(tmp) / "copy"
                    shutil.copyfile(source, copy)
                    if digest(copy) != sha:
                        raise RecoveryError(f"复制过程中内容已变化：{name}")
                    copy.replace(obj)
                entries[name] = sha
            data = dict(
                point=point,
                workspace=wid,
                time=now.isoformat(),
                reason=reason,
                version=version,
                counts=counts,
                db_sha256=digest(stage / DB),
                files=entries,
            )
            write_json(stage / "manifest.json", data)
            stage.rename(folder / point)
        self.last_error = None
        return data

    def restore(self, wid, point, target):
        folder, data = self.manifest(wid, point)
        target = Path(target).resolve()
        if target.exists() or target.is_relative_to(self.root):
            raise RecoveryError(
                "请为恢复副本选择一个尚不存在、且位于恢复目录之外的新目录。"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=target.parent, prefix=".ve-restore-"
        ) as temp:
            stage = Path(temp) / "workspace"
            stage.mkdir()
            shutil.copyfile(folder / DB, stage / DB)
            if digest(stage / DB) != data["db_sha256"]:
                raise RecoveryError("恢复点的数据库校验失败。")
            original_id = inspect_db(stage)
            if original_id and original_id != wid:
                raise RecoveryError("恢复点的数据库属于另一工作区。")
            for name, sha in data["files"].items():
                dest = inside(stage, name)
                obj = self.root / "objects" / sha
                if not obj.is_file():
                    raise RecoveryError(f"恢复点缺少文件：{name}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(obj, dest)
                if digest(dest) != sha:
                    raise RecoveryError(f"恢复文件校验失败：{name}")
            with closing(connect(stage, "rw")) as db, db:
                for project, name, sha in db.execute(
                    "SELECT project,path,sha256 FROM assets"
                ):
                    key = (Path("projects") / project / name).as_posix()
                    if data["files"].get(key) != sha:
                        raise RecoveryError(f"恢复清单缺少数据库引用的素材：{key}")
                if not original_id:
                    set_identity(db, wid, 0)
            write_json(stage / MARK, {"id": wid})
            stage.rename(target)
        return target
