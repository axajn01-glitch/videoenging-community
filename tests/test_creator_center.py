"""Exercise the local export and default-browser handoff without network or generation."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from videoengine.app import Workspace, insert_job, note
from videoengine.offline_loop import FileEventLoop


SAMPLE = Path(__file__).resolve().parents[1] / "benchmark" / "step6" / "native-offline"
HOST = "127.0.0.1:8190"
DISCLOSURE = {"X-Videoengine-Disclosure": "ai-rights-territory-confirmed"}


class CreatorCenterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = FileEventLoop()
        self.addCleanup(self.loop.close)
        self.ws = Workspace(Path(tmp.name) / "workspace")
        self.app = self.ws.application()
        self.app.freeze()
        launch = patch("videoengine.app.os.startfile", create=True)
        self.open = launch.start()
        self.addCleanup(launch.stop)
        state = json.loads(self.request("/api/profiles", "GET").body)
        consent = self.request("/api/terms", body={
            "profile": state["active"], "version": state["terms"]["version"],
            "accept": True, "territory": "allowed", "rights": True,
        })
        self.assertIs(json.loads(consent.body)["accepted"], True)
        self.pid = json.loads(self.request("/api/projects").body)["id"]
        self.route = f"/api/projects/{self.pid}"
        self.ws.start = Mock(side_effect=AssertionError("unexpected production"))

    def request(self, url, method="POST", *, headers=None, body=None):
        opts = {"Host": HOST, "Origin": "http://" + HOST, **(headers or {})}
        extra = {}
        if body is not None:
            opts["Content-Type"] = "application/json"
            extra["payload"] = Mock(at_eof=lambda: False, readany=AsyncMock(side_effect=[json.dumps(body).encode(), b""]))
        req = make_mocked_request(method, url, opts, loop=self.loop, **extra)
        return self.loop.run_until_complete(self.app._handle(req))

    def test_only_explicit_local_post_for_current_users_export(self):
        with self.ws.db() as db:
            note(db, self.pid, "assistant", "不能导出", "error")
            note(db, self.pid, "assistant", "已导出", "export", {"job": "archived"})
            mid = db.execute("SELECT max(id) FROM messages").fetchone()[0]
        base = self.route + "/exports/"
        url = f"{base}{mid}/open-douyin"
        self.assertRaises(web.HTTPNotFound, self.request, f"{base}{mid-1}/open-douyin")
        self.assertRaises(web.HTTPMethodNotAllowed, self.request, url, "GET")
        self.assertRaises(web.HTTPForbidden, self.request, url, headers={**DISCLOSURE, "Origin": "https://example.org"})
        self.assertRaises(web.HTTPForbidden, self.request, url, headers={**DISCLOSURE, "Origin": ""})
        self.assertRaises(web.HTTPBadRequest, self.request, url + "?url=other")
        self.assertRaises(web.HTTPBadRequest, self.request, url, body={"url": "other"})
        self.assertRaises(web.HTTPForbidden, self.request, url, headers={**DISCLOSURE, "Cookie": "ve_profile=invalid"})
        other = json.loads(self.request("/api/profiles", body={"name": "独立用户"}).body)["id"]
        self.assertRaises(web.HTTPNotFound, self.request, url, headers={**DISCLOSURE, "Cookie": "ve_profile=" + other})
        self.open.assert_not_called()
        # A historical message without an actual completed film cannot launch a page.
        self.assertRaises(web.HTTPConflict, self.request, url, headers=DISCLOSURE)
        self.open.assert_not_called()

    @unittest.skipUnless((SAMPLE / "verified-export.json").is_file(), "local STEP 06 footage unavailable")
    def test_existing_film_downloads_and_browser_failure_preserve_files(self):
        historical = json.loads((SAMPLE / "verified-export.json").read_bytes())["retake"]["exports"]
        folder = self.ws.home / "projects" / self.pid
        folder.mkdir(parents=True, exist_ok=True)
        data = {"job": "existing"}
        expected = {}
        with self.ws.db() as db:
            insert_job(db, self.pid, "existing", {"mode": "rough_cut"})
            db.execute("UPDATE jobs SET state='complete' WHERE id='existing'")
            for key, kind in (("video", "video"), ("cover", "cover"), ("title_file", "title")):
                source = SAMPLE / historical[kind]["file"]
                target = folder / source.name
                shutil.copyfile(source, target)
                data[key] = self.ws.register(db, self.pid, target, key, source.name)
                expected[key] = historical[kind]["sha256"]
            note(db, self.pid, "assistant", "原片", "video", data)
        self.request(self.route + "/messages", body={"text": "导出第 1 版", "request_id": "export"})
        msg = json.loads(self.request(self.route, "GET").body)["messages"][-1]
        self.assertEqual(msg["kind"], "export")
        self.assertIn("主动声明 AI", msg["text"])
        self.assertEqual(msg["payload"]["export_receipt"]["sha256"], expected)
        self.open.assert_not_called()
        url = self.route + f"/exports/{msg['id']}/open-douyin"
        self.open.side_effect = OSError("default browser unavailable")
        with self.assertRaises(web.HTTPServiceUnavailable) as err:
            self.request(url, headers=DISCLOSURE)
        self.assertIn("默认浏览器", err.exception.text)
        self.open.side_effect = None
        self.assertEqual(json.loads(self.request(url, headers=DISCLOSURE).body), {"dispatched": True})
        self.assertEqual(self.open.call_count, 2)
        self.open.assert_called_with("https://creator.douyin.com/")
        for key, sha in expected.items():
            reply = self.request(msg["payload"][key]["url"], "GET")
            self.assertIsInstance(reply, web.FileResponse)
            self.assertEqual(hashlib.sha256(reply._path.read_bytes()).hexdigest(), sha)
        self.ws.start.assert_not_called()
