"""Local, per-workspace and per-profile consent. No IP lookup or remote service."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from aiohttp import web

from .recovery import write_json


LICENSES = Path(__file__).resolve().parents[1] / "installer" / "licenses"
# Bump this revision when changing the user-facing commitments. Both complete
# license files (including their exhibits) also participate in the version.
REVISION = "videoenging-personal-v1"
REQUIRED = {"Cache-Control": "no-store", "X-Videoengine-Terms": "required"}


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _unique(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("duplicate field")
    return result


class LocalTerms:
    def __init__(self, root, workspace):
        # Keep consents separate from projects and their recovery points.
        self.root, self.workspace = root, workspace
        self.documents, self.version = {}, ""
        try:
            docs = {"h3": (LICENSES / "MiniMax-H3.txt").read_bytes(),
                    "image": (LICENSES / "MiniMax-H3-Image.txt").read_bytes()}
            if not all(b"V. Use Restrictions" in doc and b"Exhibit A" in doc for doc in docs.values()):
                return
            self.documents = {k: v.decode("utf-8") for k, v in docs.items()}
            self.version = _digest([REVISION, *(hashlib.sha256(doc).hexdigest() for doc in docs.values())])
        except (OSError, UnicodeError):
            # Leave recovery and profile selection available even for a damaged install.
            pass

    def receipt(self, profile):
        return self.root / ("user-terms-" + _digest([self.workspace, profile]) + ".json")

    def accepted(self, profile):
        if not self.version:
            return False
        path = self.receipt(profile)
        try:
            with path.open("rb") as stream:
                raw = stream.read(2049)
            if len(raw) > 2048:
                return False
            record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            if not isinstance(record, dict) or record.get("accepted") is not True:
                return False
            checksum = record.pop("sha256", None)
            return (record.get("binding") == path.stem and record.get("version") == self.version
                    and record.get("territory") == "allowed" and record.get("rights") is True
                    and bool(record.get("at")) and checksum == _digest(record))
        except (OSError, ValueError, RecursionError):
            return False

    def require(self, profile):
        if not self.accepted(profile):
            raise web.HTTPForbidden(text="请先确认当前用户的模型协议、使用地区和素材权利。", headers=REQUIRED)

    def status(self, profile):
        return {"accepted": self.accepted(profile), "version": self.version}

    def update(self, profile, data):
        if not isinstance(data, dict) or type(data.get("accept")) is not bool:
            raise web.HTTPBadRequest(text="请选择是否接受模型协议。")
        if data.get("profile") != profile or data.get("version") != self.version:
            raise web.HTTPConflict(text="本地用户或协议版本已变更，请重新打开工作台。")
        denied = data["accept"] and (data.get("territory") != "allowed" or data.get("rights") is not True)
        path = self.receipt(profile)
        record = {"accepted": False}
        if data["accept"] and not denied:
            if not self.version:
                raise web.HTTPServiceUnavailable(text="本地模型协议缺失或无法读取，暂时不能启用制作。")
            record = {"accepted": True, "binding": path.stem, "version": self.version, "territory": "allowed",
                      "rights": True, "at": datetime.now(timezone.utc).isoformat()}
            record["sha256"] = _digest(record)
        try:
            write_json(path, record)
        except OSError as exc:
            raise web.HTTPServiceUnavailable(text="无法更新本机协议记录，请检查磁盘和写入权限。") from exc
        if denied:
            raise web.HTTPForbidden(text="当前使用地区或素材权利未确认，无法启用制作。", headers=REQUIRED)
        return self.status(profile)

    async def document(self, request):
        if not self.version:
            raise web.HTTPServiceUnavailable(text="本地模型协议缺失或无法读取。")
        return web.Response(text=self.documents[request.match_info["model"]], content_type="text/plain",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


async def submission(request):
    if request.headers.get("Origin") != "http://" + request.host:
        raise web.HTTPForbidden(text="请从本机工作台确认模型协议。")
    if request.content_type != "application/json" or request.query_string or (request.content_length or 0) > 2048:
        raise web.HTTPBadRequest(text="请使用工作台内的协议确认表单。")
    try:
        raw = await request.read()
        if len(raw) > 2048:
            raise ValueError
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise web.HTTPBadRequest(text="协议确认信息无法识别。") from exc


def require_disclosure(request):
    if request.headers.get("X-Videoengine-Disclosure") != "ai-rights-territory-confirmed":
        raise web.HTTPForbidden(text="请先确认有权公开此作品、展示范围符合许可，并会在发布时显著标识 AI 生成内容。")
