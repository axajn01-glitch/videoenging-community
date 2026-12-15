"""Installed release identity, write admission and handoff between local workbenches."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from aiohttp import ClientError, ClientSession, ClientTimeout, web


CHANNELS = ("stable", "preview")


def _record(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def running_release():
    """Identify this process, never the version another installer has just activated."""
    manifest = os.environ.get("VIDEOENGINE_RELEASE_MANIFEST")
    version = os.environ.get("VIDEOENGINE_RELEASE_VERSION")
    channel = os.environ.get("VIDEOENGINE_RELEASE_CHANNEL", "stable")
    if manifest:
        if not re.fullmatch(r"[0-9a-f]{64}", manifest) or not version or channel not in CHANNELS:
            raise ValueError("工作台的运行版本标识无效。")
    else:
        slot = Path(__file__).resolve().parents[2]
        receipt = slot / "install-receipt.json"
        if slot.parent.name == "versions" and receipt.is_file():
            data = _record(receipt)
            manifest = data["manifest"]
            if not re.fullmatch(r"[0-9a-f]{64}", manifest) or slot.name != manifest[:24]:
                raise ValueError("程序位置与安装回执不一致。")
            version = data["version"]
            channel = data.get("channel") or "stable"
        else:
            return {"version": "开发版", "manifest": None, "channel": "development"}
    return {"version": version, "manifest": manifest, "channel": channel}


def _public(record):
    return {key: record[key] for key in ("version", "manifest", "channel")}


def _json(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


class ReleaseSession:
    def __init__(self, home, wid, *, workspace=None, requested=None, release_locks=None):
        self.running = running_release()
        registry = os.environ.get("VIDEOENGINE_REGISTRY_DIR")
        self.registry = Path(registry) if registry and self.running["manifest"] else None
        self.home = Path(home).resolve()
        # A restored copy may carry the original workspace ID. Bind a page to its
        # actual location as well, using an ASCII value even for Chinese paths.
        self.location = hashlib.sha256(os.fsencode(os.path.normcase(self.home))).hexdigest()
        self.requested = Path(requested or home).resolve()
        self.wid = wid
        self.workspace = workspace
        self.release_locks = release_locks
        self.retired = False
        self.writes = 0
        self.launch_lock = asyncio.Lock()

    def installed(self, channel):
        if self.registry is None:
            return self.running if self.running["channel"] == channel else None
        path = self.registry / (channel + ".json")
        if not path.exists():
            return None
        record = _record(path)
        if (record.get("channel") != channel or not isinstance(record.get("version"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("manifest", "")))
                or not Path(record["root"]).is_absolute()
                or not Path(record["workspace"]).is_absolute()
                or str(record["slot"]).replace("\\", "/") != "versions/" + record["manifest"][:24]):
            raise ValueError("安装版本登记与程序目录不一致。")
        return record

    def target(self, wanted=None):
        current = self.installed(self.running["channel"])
        if current and (not wanted or wanted == current["manifest"]):
            return current
        if wanted and self.registry:
            for channel in CHANNELS:
                other = self.installed(channel)
                if other and other["manifest"] == wanted and self.same_home(other):
                    return other
        return None

    def same_home(self, record):
        return not self.registry or Path(record["workspace"]).resolve() in (self.home, self.requested)

    def busy(self):
        return bool(self.writes or (self.workspace and any(not t.done() for t in self.workspace.tasks)))

    def state(self, wanted=None):
        record = self.target(wanted)
        choices = []
        if self.registry:
            for channel in CHANNELS:
                item = self.installed(channel)
                if item and self.same_home(item):
                    choices.append(_public(item))
        return {
            "managed": self.registry is not None, "running": self.running,
            "required": _public(record) if record else None,
            "current": bool(record and not self.retired and record["manifest"] == self.running["manifest"]
                            and record["channel"] == self.running["channel"] and self.same_home(record)),
            "retired": self.retired, "workspace_id": self.wid, "workspace": str(self.home),
            "workspace_location": self.location, "busy": self.busy(),
            "choices": choices,
        }

    async def status(self, request):
        return _json(self.state(request.query.get("target")))

    def workspace_matches(self, request, *, required):
        wid = request.headers.get("X-Videoengine-Workspace")
        location = request.headers.get("X-Videoengine-Location")
        # Older managed pages know the manifest and workspace ID only. A legacy
        # page with neither must never submit to a newly reused loopback port.
        if required and not wid:
            return False
        return ((wid is None or wid == self.wid)
                and (location is None or location == self.location))

    @web.middleware
    async def guard(self, request, handler):
        if request.path in ("/api/release", "/api/release/retire", "/api/release/open"):
            return await handler(request)
        write = request.method not in ("GET", "HEAD", "OPTIONS")
        if self.registry and (write or self.retired):
            if write and request.path.endswith("/messages"):
                await request.read()
            state = self.state(request.headers.get("X-Videoengine-Target"))
            # The dedicated recovery/migration form can run before a workspace
            # has an identity. It still cannot write via a retired service.
            required = write and not request.path.startswith("/api/recovery/")
            page = request.headers.get("X-Videoengine-Page")
            if (not state["current"] or not self.workspace_matches(request, required=required)
                    or ((required or page is not None) and page != self.running["manifest"])):
                return _json({"code": "RELEASE_MISMATCH", **state}, 409)
        if write:
            self.writes += 1
        try:
            return await handler(request)
        finally:
            if write:
                self.writes -= 1

    async def retire(self, request):
        if not self.registry or request.content_type != "application/json":
            raise web.HTTPBadRequest(text="此服务没有已登记的升级目标。")
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("workspace"), str):
            raise web.HTTPBadRequest(text="缺少待交接的工作区。")
        # The installer hands the daily service to the activation in its own
        # channel. A preview selection cannot retire a stable service.
        record = self.installed(self.running["channel"])
        if (not record or not self.same_home(record) or payload.get("target") != record["manifest"]
                or record["manifest"] == self.running["manifest"]
                or Path(payload.get("workspace", "")).resolve() != Path(record["workspace"]).resolve()):
            raise web.HTTPConflict(text="交接目标与已激活的项目工作区不一致。")
        if self.busy():
            raise web.HTTPConflict(text="旧工作台正在处理任务，请在任务完成后从原入口重试。")
        if not self.retired:
            if self.release_locks is None:
                raise web.HTTPConflict(text="请先退出旧工作台，再从原入口打开新版本。")
            self.retired = True
            self.release_locks()
        return _json({"retired": True, "workspace_id": self.wid})

    async def service_url(self, record, client):
        root = Path(record["root"])
        try:
            info = _record(root / "server.json")
            port = int(info["port"])
            if not 0 < port < 65536:
                return None
            url = f"http://127.0.0.1:{port}/"
            async with client.get(url+"api/release", allow_redirects=False) as reply:
                if reply.status != 200:
                    return None
                identity = await reply.json()
            actual = Path(identity["workspace"])
            if (identity["current"] is True and identity["managed"] is True
                    and identity["running"]["manifest"] == record["manifest"]
                    and identity["running"]["channel"] == record["channel"]
                    and identity["workspace_id"] == self.wid):
                if not actual.is_absolute() or actual.resolve() != self.home:
                    raise web.HTTPConflict(text="同名工作区位于不同目录。请核对原项目位置后再切换。")
                return url
        except (OSError, KeyError, TypeError, ValueError, ClientError, asyncio.TimeoutError):
            pass
        return None

    async def open_target(self, request):
        if not self.registry or request.content_type != "application/json":
            raise web.HTTPBadRequest(text="请选择已安装的本机版本。")
        body = await request.json()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="缺少指定版本。")
        record = self.target(body.get("target"))
        if (not record or record["manifest"] != body.get("target") or not self.same_home(record)
                or not self.wid or body.get("workspace_id") != self.wid
                or not self.workspace_matches(request, required=False)):
            raise web.HTTPConflict(text="已激活的版本或工作区发生变化，请重新核对。")
        async with self.launch_lock, ClientSession(timeout=ClientTimeout(total=2),trust_env=False) as client:
            url = await self.service_url(record, client)
            if not url:
                if self.busy():
                    raise web.HTTPConflict(text="旧工作台仍有任务，请等任务完成后再打开。")
                exe = Path(record["root"]) / "VIDEOENGINE.exe"
                if os.name != "nt" or not exe.is_file():
                    raise web.HTTPServiceUnavailable(text="未找到已登记的本机启动器。")
                env = dict(os.environ, VIDEOENGINE_NO_BROWSER="1")
                subprocess.Popen([str(exe)], cwd=exe.parent, env=env)
                for _ in range(100):
                    await asyncio.sleep(.5)
                    url = await self.service_url(record, client)
                    if url:
                        break
            if not url:
                raise web.HTTPServiceUnavailable(text="指定版本尚未打开同一工作区。请从日常入口查看启动提示，再重试。")
        return _json({"url":url,"manifest":record["manifest"],"workspace_id":self.wid})

    def attach(self, app):
        app.middlewares.append(self.guard)
        app.router.add_get("/api/release", self.status)
        app.router.add_post("/api/release/retire", self.retire)
        app.router.add_post("/api/release/open", self.open_target)
