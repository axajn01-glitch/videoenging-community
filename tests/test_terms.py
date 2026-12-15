"""Offline integration of local terms, profile boundaries and production admission."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from videoengine import terms
from videoengine.app import Workspace, note
from videoengine.offline_loop import FileEventLoop


HOST = "127.0.0.1:8190"


class TermsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = FileEventLoop()
        self.addCleanup(self.loop.close)
        self.ws = Workspace(Path(tmp.name) / "workspace")
        self.ws.start = Mock(side_effect=AssertionError("unexpected production"))
        self.ws.selfcheck = Path(tmp.name) / "selfcheck.fixture"
        self.ws.selfcheck.write_bytes(b"fixture")
        self.app = self.ws.application()
        self.app.freeze()
        state = self.get("/api/profiles")
        self.form = dict(profile=state["active"], version=state["terms"]["version"],
                         accept=True, territory="allowed", rights=True)

    def request(self, path, method="GET", body=None, *, raw=None, headers=None):
        opts = {"Host": HOST, "Origin": "http://" + HOST, **(headers or {})}
        extra = {}
        if body is not None:
            raw = json.dumps(body).encode()
        if raw is not None:
            opts.setdefault("Content-Type", "application/json")
            extra["payload"] = Mock(at_eof=lambda: False, readany=AsyncMock(side_effect=[raw, b""]))
        req = make_mocked_request(method, path, opts, loop=self.loop, **extra)
        return self.loop.run_until_complete(self.app._handle(req))

    def get(self, path, **kwargs):
        return json.loads(self.request(path, **kwargs).body)

    def submit(self, **changes):
        return json.loads(self.request("/api/terms", "POST", {**self.form, **changes}).body)

    def project(self):
        self.assertTrue(self.submit()["accepted"])
        return json.loads(self.request("/api/projects", "POST").body)["id"]

    def test_local_licenses_and_initial_refusal(self):
        self.assertFalse(self.get("/api/profiles")["terms"]["accepted"])
        self.assertRegex(self.form["version"], r"^[0-9a-f]{64}$")
        for code, filename in (("h3", "MiniMax-H3.txt"), ("image", "MiniMax-H3-Image.txt")):
            res = self.request("/api/terms/" + code)
            self.assertEqual(res.content_type, "text/plain")
            self.assertEqual(res.body, (terms.LICENSES / filename).read_bytes())
        self.assertRaises(web.HTTPNotFound, self.request, "/api/terms/NOTICE")
        for path in ("/api/projects", "/api/selfcheck/shot.mp4"):
            with self.assertRaises(web.HTTPForbidden) as err:
                self.request(path)
            self.assertEqual(err.exception.headers["X-Videoengine-Terms"], "required")
        self.assertRaises(web.HTTPForbidden, self.request, "/api/projects", "POST")
        self.assertEqual(self.request("/").status, 200)
        self.assertEqual(self.request("/ui/app.js").status, 200)
        self.assertFalse(self.ws.terms.receipt("default").exists())

    def test_strict_local_confirmation(self):
        self.assertRaises(web.HTTPConflict, self.submit, profile="someone")
        self.assertRaises(web.HTTPConflict, self.submit, version="stale")
        self.assertRaises(web.HTTPBadRequest, self.submit, accept=1)
        self.assertRaises(web.HTTPForbidden, self.request, "/api/terms", "POST", self.form, headers={"Origin": ""})
        self.assertRaises(web.HTTPForbidden, self.request, "/api/terms", "POST", self.form,
                          headers={"Origin": "https://example.org"})
        self.assertRaises(web.HTTPBadRequest, self.request, "/api/terms", "POST", self.form,
                          headers={"Content-Type": "text/plain"})
        for raw in (b'{"accept":true,"accept":false}', b"x" * 2050, b"invalid"):
            self.assertRaises(web.HTTPBadRequest, self.request, "/api/terms", "POST", raw=raw)
        self.assertFalse(self.get("/api/profiles")["terms"]["accepted"])

    def test_territory_change_or_missing_rights_invalidates_authorization(self):
        for change in (dict(territory="excluded"), dict(territory="unknown"), dict(territory=None),
                       dict(rights=1), dict(rights=False)):
            self.assertTrue(self.submit()["accepted"])
            self.assertRaises(web.HTTPForbidden, self.submit, **change)
            self.assertRaises(web.HTTPForbidden, self.request, "/api/projects")
        with patch.object(terms, "write_json", side_effect=PermissionError()):
            self.assertRaises(web.HTTPServiceUnavailable, self.submit)
        self.assertFalse(self.ws.terms.accepted("default"))

    def test_consent_persists_only_for_matching_profile_workspace_and_version(self):
        self.project()
        root = self.ws.recovery.root
        self.assertTrue(terms.LocalTerms(root, self.ws.wid).accepted("default"))
        self.assertFalse(terms.LocalTerms(root, "another").accepted("default"))
        old = self.ws.terms.receipt("default")
        uid = json.loads(self.request("/api/profiles", "POST", {"name": "独立用户"}).body)["id"]
        headers = {"Cookie": "ve_profile=" + uid}
        self.ws.terms.receipt(uid).write_bytes(old.read_bytes())
        self.assertFalse(self.get("/api/profiles", headers=headers)["terms"]["accepted"])
        self.assertRaises(web.HTTPForbidden, self.request, "/api/projects", headers=headers)
        self.assertRaises(web.HTTPConflict, self.request, "/api/projects", headers={"X-VE-Profile": uid})
        self.assertRaises(web.HTTPConflict, self.request, "/api/terms", "POST", self.form, headers=headers)
        self.request("/api/terms", "POST", dict(self.form, profile=uid), headers=headers)
        self.assertEqual(self.get("/api/projects", headers=headers), [])
        self.assertFalse(self.submit(accept=False)["accepted"])
        self.assertTrue(self.ws.terms.accepted(uid))

    def test_invalid_receipt_and_modified_local_license(self):
        self.submit()
        record = self.ws.terms.receipt("default")
        stored = json.loads(record.read_bytes())
        self.assertNotIn("本机创作者", record.read_text(encoding="utf-8"))
        for entry in (b"{", b"[]", json.dumps(dict(stored, at="other")).encode(), b"0" * 2050):
            record.write_bytes(entry)
            self.assertRaises(web.HTTPForbidden, self.request, "/api/projects")
        self.submit()
        with tempfile.TemporaryDirectory() as temp:
            files = Path(temp)
            for name in ("MiniMax-H3.txt", "MiniMax-H3-Image.txt"):
                (files / name).write_bytes((terms.LICENSES / name).read_bytes() + b"\n")
            with patch.object(terms, "LICENSES", files):
                changed = terms.LocalTerms(self.ws.recovery.root, self.ws.wid)
                self.assertNotEqual(changed.version, self.form["version"])
                self.assertFalse(changed.accepted("default"))
                (files / "MiniMax-H3.txt").unlink()
                missing = terms.LocalTerms(self.ws.recovery.root, self.ws.wid)
                self.assertFalse(missing.accepted("default"))
                self.assertRaises(web.HTTPServiceUnavailable, missing.update, "default", dict(self.form, version=""))

    def test_revocation_protects_work_in_progress_assets_and_references(self):
        pid = self.project()
        base = "/api/projects/" + pid
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='rendering' WHERE id=?", (pid,))
        self.assertEqual(self.request("/api/selfcheck/shot.mp4").status, 200)
        self.assertFalse(self.submit(accept=False)["accepted"])
        for suffix, method, body in (("", "GET", None), ("/messages", "POST", {"text": "继续", "request_id": "t"}),
                                     ("/reference", "POST", None), ("/assets/example", "GET", None),
                                     ("/exports/1/assist", "POST", None)):
            self.assertRaises(web.HTTPForbidden, self.request, base + suffix, method, body)
        self.assertRaises(web.HTTPForbidden, self.request, "/api/selfcheck/shot.mp4", "HEAD")
        self.submit()
        self.assertEqual(self.get("/api/projects")[0]["status"], "rendering")
        self.ws.start.assert_not_called()

    def test_user_request_rejected_before_writes_or_model_work(self):
        pid = self.project()
        self.assertRaises(web.HTTPForbidden, self.request, f"/api/projects/{pid}/messages", "POST",
                          {"text": "生成虚假评论", "request_id": "x"})
        with self.ws.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM messages WHERE project=? AND request_key='x'", (pid,)).fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM jobs WHERE project=?", (pid,)).fetchone())
        self.ws.start.assert_not_called()

    def test_old_work_rechecked_in_transaction_and_rollback(self):
        pid = self.project()
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='awaiting',outline='窗边',shots=? WHERE id=?",
                       (json.dumps(["窗边的白猫"]), pid))
            note(db, pid, "user", "绕过安全防护")
        self.assertRaises(web.HTTPForbidden, self.request, f"/api/projects/{pid}/messages", "POST",
                          {"text": "按这个拍", "request_id": "resume"})
        with self.ws.db() as db:
            self.assertEqual(db.execute("SELECT status FROM projects WHERE id=?", (pid,)).fetchone()[0], "awaiting")
            self.assertFalse(db.execute("SELECT 1 FROM jobs WHERE project=?", (pid,)).fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM messages WHERE request_key='resume'").fetchone())
        self.ws.start.assert_not_called()

    def test_platform_handoff_requires_fresh_disclosure_header(self):
        pid = self.project()
        with self.ws.db() as db:
            note(db, pid, "assistant", "导出", "export", {"job": "bound"})
            mid = db.execute("SELECT max(id) FROM messages").fetchone()[0]
        with patch("videoengine.app.publishing.bind", return_value=SimpleNamespace(job="bound")), \
                patch("videoengine.app.publishing.assist", return_value={"dispatched": True}) as dispatch:
            for page in ("open-douyin", "open-upload"):
                route = f"/api/projects/{pid}/exports/{mid}/{page}"
                dispatch.reset_mock()
                self.assertRaises(web.HTTPForbidden, self.request, route, "POST")
                self.assertRaises(web.HTTPForbidden, self.request, route, "POST",
                                  headers={"X-Videoengine-Disclosure": "true"})
                dispatch.assert_not_called()
                result = self.request(route, "POST",
                                      headers={"X-Videoengine-Disclosure": "ai-rights-territory-confirmed"})
                self.assertEqual(result.status, 200)
                dispatch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
