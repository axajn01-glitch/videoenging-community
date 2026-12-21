"""Isolated HTTP export checks; no browser, model, upload or platform API."""
import hashlib
import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from videoengine import publishing
from videoengine.app import Workspace, encode, insert_job, note
from videoengine.offline_loop import FileEventLoop


SAMPLE = Path(__file__).resolve().parents[1] / "benchmark" / "step6" / "native-offline"
FILES = {"video": "rough-cut.mp4", "cover": "cover.jpg", "title_file": "title.txt"}
HOST = "127.0.0.1:8190"
DISCLOSURE = {"X-Videoengine-Disclosure": "ai-rights-territory-confirmed"}


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = FileEventLoop()
        self.addCleanup(self.loop.close)
        self.ws = Workspace(Path(tmp.name) / "workspace")
        self.app = self.ws.application()
        self.app.freeze()
        self.ws.start = Mock(side_effect=AssertionError("must not render"))
        dispatch = patch.object(publishing.os, "startfile", create=True)
        self.open = dispatch.start()
        self.addCleanup(dispatch.stop)
        state = self.request("/api/profiles", method="GET")
        consent = self.request("/api/terms", body={
            "profile": state["active"], "version": state["terms"]["version"],
            "accept": True, "territory": "allowed", "rights": True,
        })
        self.assertIs(consent["accepted"], True)
        self.pid = self.request("/api/projects")["id"]
        self.route = "/api/projects/" + self.pid
        self.root = self.ws.home / "projects" / self.pid
        self.add_film("original")
        self.add_film("retake", sample=self._testMethodName == "test_actual_media_and_version")
        self.chat("恢复首版")
        self.msg = self.chat("导出第2版")
        self.assertEqual(self.msg["kind"], "export")
        self.url = f"{self.route}/exports/{self.msg['id']}/"
        self.open.assert_not_called()

    def request(self, url, *, body=None, headers=None, method="POST"):
        headers = {"Host": HOST, "Origin": "http://" + HOST, **(headers or {})}
        payload = Mock(at_eof=lambda: True)
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = Mock(at_eof=lambda: False, readany=AsyncMock(side_effect=[json.dumps(body).encode(), b""]))
        req = make_mocked_request(method, url, headers, loop=self.loop, payload=payload)
        reply = self.loop.run_until_complete(self.app._handle(req))
        return json.loads(reply.body)

    def add_film(self, job, sample=False):
        directory = self.root / "productions" / job
        directory.mkdir(parents=True)
        data = {"job": job, "candidate": job == "retake"}
        with self.ws.db() as db:
            insert_job(db, self.pid, job, {"mode": "rough_cut"})
            db.execute("UPDATE jobs SET plan=?,state='complete' WHERE id=?",
                       (encode({"script": "两人在车站相遇。"}), job))
            for key, name in FILES.items():
                path = directory / name
                if sample:
                    shutil.copyfile(SAMPLE / name, path)
                else:
                    path.write_text(job + " " + key + "\n", encoding="utf-8")
                data[key] = self.ws.register(db, self.pid, path, key, name)
            note(db, self.pid, "assistant", "完成", "video", data)

    def chat(self, text):
        self.request(self.route + "/messages", body={"text": text, "request_id": text})
        return self.request(self.route, method="GET")["messages"][-1]

    @unittest.skipUnless((SAMPLE / "rough-cut.mp4").is_file() and shutil.which("ffprobe"), "local footage needed")
    def test_actual_media_and_version(self):
        view = self.request(self.url + "assist")
        self.assertEqual((view["job"], view["version"], view["copied"]), ("retake", 2, False))
        self.assertEqual(self.request(self.route, method="GET")["active_version_job"], "original")
        self.assertEqual(view["title"], (SAMPLE / "title.txt").read_text(encoding="utf-8").strip())
        self.assertIn("车站", view["description"])
        self.assertIn("#旅行", view["topics"])
        self.assertFalse((self.root / "发布素材").exists())
        media = view["media"]
        self.assertEqual((media["format"], media["width"], media["height"], media["duration"]), ("MP4", 480, 640, 20))
        self.assertEqual((media["audio_tracks"], media["audio_codec"], media["video_codec"]), (1, "aac", "h264"))
        self.assertIn("声明 AI", self.msg["text"])
        self.open.assert_not_called()
        self.ws.start.assert_not_called()

    @patch("videoengine.publishing.shutil.which", return_value="ffprobe")
    def test_ai_marker_read_from_the_actual_mp4_not_the_title_or_chat(self, _):
        path = self.root / "productions" / "retake" / FILES["video"]
        original = path.read_bytes()
        streams = [dict(codec_type="video", codec_name="h264", width=480, height=640)]
        label = "本作品含 AI 生成内容"
        for comment, expected in [(None, False), ("未标注", False), (label, True)]:
            tags = dict(title=label, major_brand="isom")
            if comment is not None:
                tags["comment"] = comment
            body = dict(format=dict(format_name="mov,mp4", duration=20, tags=tags), streams=streams)
            with self.subTest(comment=comment), patch.object(publishing.subprocess, "run") as probe:
                probe.return_value = Mock(stdout=json.dumps(body).encode(), stderr=b"")
                result = self.request(self.url + "assist")["media"]
                self.assertIn("format_tags=major_brand,comment", probe.call_args.args[0][
                    probe.call_args.args[0].index("-show_entries") + 1])
                self.assertIs(result["ai_disclosure"], expected)
                self.assertEqual(any("AI" in warning for warning in result["warnings"]), not expected)
                self.assertTrue(any("音轨" in warning for warning in result["warnings"]))
                self.assertEqual(path.read_bytes(), original)
        self.open.assert_not_called()

    @patch("videoengine.publishing.shutil.which", return_value=None)
    def test_explicit_copy_only_and_no_overwrite(self, _):
        view = self.request(self.url + "assist")
        self.assertIsNone(view["media"])
        self.assertIn("ffprobe", view["media_error"])
        self.assertFalse((self.root / "发布素材").exists())
        saved = self.request(self.url + "save-copy")
        self.assertTrue(saved["copied"])
        self.assertEqual(saved, self.request(self.url + "save-copy"))
        paths = self.request(self.url + "paths")["paths"]
        self.assertEqual(saved["paths"], paths)
        for key, file in paths.items():
            self.assertEqual(Path(file).parent, Path(saved["folder"]))
            self.assertEqual(hashlib.sha256(Path(file).read_bytes()).hexdigest(),
                             self.msg["payload"]["export_receipt"]["sha256"][key])
        self.assertEqual(len(list(Path(saved["folder"]).iterdir())), 3)
        self.request(self.url + "open-folder")
        self.open.assert_called_once_with(saved["folder"])
        title = Path(paths["title_file"])
        title.write_text("my edit", encoding="utf-8")
        self.assertRaises(web.HTTPConflict, self.request, self.url + "save-copy")
        self.assertEqual(title.read_text(encoding="utf-8"), "my edit")
        self.assertEqual(Path(view["paths"]["title_file"]).read_text(encoding="utf-8").strip(), "retake title_file")

    def test_each_external_handoff_requires_a_declaration(self):
        for action in ("open-upload", "open-douyin"):
            for headers in ({}, {"X-Videoengine-Disclosure": "true"}):
                with self.subTest(action=action, headers=headers):
                    self.assertRaises(web.HTTPForbidden, self.request, self.url + action, headers=headers)
        self.open.assert_not_called()
        self.assertFalse((self.root / "发布素材").exists())

    def test_upload_and_fallback_dispatch_are_fixed(self):
        self.assertEqual(self.request(self.url + "open-upload", headers=DISCLOSURE), {"dispatched": True, "target": "upload"})
        self.open.assert_called_once_with("https://creator.douyin.com/creator-micro/content/upload")
        self.assertRaises(web.HTTPForbidden, self.request, self.url + "open-douyin")
        self.open.assert_called_once()
        self.request(self.url + "open-douyin", headers=DISCLOSURE)
        self.open.assert_called_with("https://creator.douyin.com/")
        self.open.side_effect = OSError("offline")
        self.assertRaises(web.HTTPServiceUnavailable, self.request, self.url + "open-upload", headers=DISCLOSURE)
        self.open.side_effect = PermissionError("denied")
        self.assertRaises(web.HTTPForbidden, self.request, self.url + "open-folder")
        self.assertFalse(self.request(self.url + "paths")["copied"])

    def test_no_foreign_user_project_parameters_or_external_origins(self):
        other = self.request("/api/projects")["id"]
        user = self.request("/api/profiles", body={"name": "用户二"})["id"]
        for action in ("open-folder", "paths", "save-copy", "assist", "open-upload", "open-douyin"):
            url = self.url + action
            declaration = DISCLOSURE if action in ("open-upload", "open-douyin") else {}
            self.assertRaises(web.HTTPNotFound, self.request, url.replace(self.pid, other), headers=declaration)
            self.assertRaises(web.HTTPNotFound, self.request, url, headers={**declaration, "Cookie": "ve_profile=" + user})
            self.assertRaises(web.HTTPForbidden, self.request, url, headers={**declaration, "Origin": ""})
            self.assertRaises(web.HTTPForbidden, self.request, url, headers={**declaration, "Origin": "https://example.org"})
            self.assertRaises(web.HTTPBadRequest, self.request, url + "?url=other")
            self.assertRaises(web.HTTPBadRequest, self.request, url, body={"path": "C:/"})
        self.open.assert_not_called()
        self.assertFalse((self.root / "发布素材").exists())

    def test_missing_changed_and_out_of_bounds_assets(self):
        cover = self.root / "productions" / "retake" / "cover.jpg"
        cover.write_bytes(b"changed")
        self.assertRaises(web.HTTPConflict, self.request, self.url + "paths")
        cover.unlink()
        self.assertRaises(web.HTTPConflict, self.request, self.url + "open-upload", headers=DISCLOSURE)
        self.assertRaises(web.HTTPConflict, self.request, self.url + "save-copy")
        outside = self.root.parent / "outside.jpg"
        outside.write_text("retake cover\n", encoding="utf-8")
        for value in ("../outside.jpg", str(outside), r"C:outside.jpg", "cover.jpg:stream"):
            with self.ws.db() as db:
                db.execute("UPDATE assets SET path=? WHERE id=?", (value, self.msg["payload"]["cover"]["id"]))
            self.assertRaises(web.HTTPConflict, self.request, self.url + "open-folder")
            self.assertRaises(web.HTTPNotFound, self.request, self.msg["payload"]["cover"]["url"], method="GET")
        self.open.assert_not_called()
        self.assertFalse((self.root / "发布素材").exists())

    def test_receipt_mismatch_and_legacy_binding(self):
        payload = self.msg["payload"]
        def replace(data):
            with self.ws.db() as db:
                db.execute("UPDATE messages SET payload=? WHERE id=?", (encode(data), self.msg["id"]))
        for field in ("job", "project_id", "workspace_id", "sha256", "film_version"):
            receipt = dict(payload["export_receipt"], **{field: "different"})
            replace(dict(payload, export_receipt=receipt))
            self.assertRaises(web.HTTPConflict, self.request, self.url + "open-douyin", headers=DISCLOSURE)
        del payload["export_receipt"]
        replace(payload)
        self.assertEqual(self.request(self.url + "paths")["version"], 2)
        replace(dict(payload, job="original"))
        self.assertRaises(web.HTTPConflict, self.request, self.url + "paths")
        self.open.assert_not_called()

    def test_english_plan_uses_that_jobs_chinese_outline(self):
        with self.ws.db() as db:
            db.execute("UPDATE jobs SET plan=?,snapshot=? WHERE id='retake'",
                       (encode({"script": "A slow tracking shot along the shore."}),
                        encode({"mode": "rough_cut", "outline": "晚霞映在海面上。"})))
            db.execute("UPDATE projects SET outline='新的故事' WHERE id=?", (self.pid,))
        result = self.request(self.url + "paths")
        self.assertEqual(result["description"], "《retake title_file》晚霞映在海面上。")
        self.assertIn("#日落", result["topics"])

    def test_never_save_through_a_redirected_folder(self):
        link = self.root / "发布素材"
        link.mkdir()
        real = Path.lstat

        def redirected(path):
            if path == link:
                return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return real(path)

        with patch.object(Path, "lstat", redirected):
            self.assertRaises(web.HTTPConflict, self.request, self.url + "save-copy")
        self.assertEqual(list(link.iterdir()), [])
