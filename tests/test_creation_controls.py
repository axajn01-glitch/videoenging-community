"""Check chat routing and registered file integrity without a renderer or media."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from videoengine.app import Workspace, encode, insert_job, note, preview_estimate
from videoengine.offline_loop import FileEventLoop


class CreationControls(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / "workspace"
        self.ws = Workspace(self.home)
        loop = FileEventLoop()
        self.addCleanup(loop.close)
        self.run_handler = loop.run_until_complete
        self.request = SimpleNamespace(method="POST", cookies={}, headers={}, json=AsyncMock())
        project = json.loads(self.run_handler(self.ws.projects(self.request)).body)
        self.pid = project["id"]
        self.request.match_info = {"pid": self.pid}
        self.directory = self.home / "projects" / self.pid
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='completed',outline='故事',shots=? WHERE id=?",
                       (encode(["进门", "落座"]), self.pid))
        for name in ("produce", "produce_frame", "discuss"):
            stub = patch.object(self.ws, name, new_callable=AsyncMock)
            self.addCleanup(stub.stop)
            stub.start()
        self.ws.start = lambda coro: coro.close()
        self.counter = 0

    def register_job(self, job, mode="rough_cut", *, candidate=False, omit=()):
        plan = {"script": job, "segments": [], "shots": [{"title": job}]}
        with self.ws.db() as db:
            insert_job(db, self.pid, job, {"mode": mode})
            db.execute("UPDATE jobs SET state='complete',plan=? WHERE id=?", (encode(plan), job))
            if mode == "frame_image":
                return
            note(db, self.pid, "assistant", "剧本", "plan", plan)
            data = {"job": job, "candidate": candidate}
            kinds = ("video", "cover", "title_file") if mode == "rough_cut" else ("video",)
            for kind in kinds:
                if kind in omit:
                    continue
                path = self.directory / (job + "-" + kind + ".bin")
                path.write_bytes(path.name.encode())
                data[kind] = self.ws.register(db, self.pid, path, kind, path.name)
            note(db, self.pid, "assistant", "完成", "video", data)
        return data

    def send(self, text):
        self.counter += 1
        self.request.json.return_value = {"text": text, "request_id": str(self.counter)}
        reply = self.run_handler(self.ws.message(self.request))
        self.assertIn(reply.status, (200, 202), reply.text)
        self.ws.discuss.assert_not_called()
        self.ws.produce_frame.assert_not_called()
        project = json.loads(self.run_handler(self.ws.get_project(self.request)).body)
        return project["messages"][-1]

    def test_repeat_ignores_subsequent_frame_job(self):
        self.register_job("film")
        self.register_job("image", "frame_image")
        self.send("按原方案再拍一版")
        self.ws.produce.assert_called_once()
        snapshot = self.ws.produce.call_args.args[2]
        self.assertEqual(snapshot["mode"], "rough_cut")
        self.assertTrue(snapshot["prepare_storyboard_frames"])
        self.assertEqual(snapshot["shots"], ["进门", "落座"])

    def test_repeat_does_not_dispatch_motion_without_a_frame(self):
        self.register_job("film")
        self.register_job("motion", "frame_motion")
        self.send("按原方案再拍一版")
        self.assertEqual(self.ws.produce.call_args.args[2]["mode"], "rough_cut")

    def test_repeat_single_shot_after_first_frame(self):
        self.register_job("preview", "preview")
        self.register_job("image", "frame_image")
        with self.ws.db() as db:
            db.execute("UPDATE projects SET shots=? WHERE id=?", (encode(["进门"]), self.pid))
        self.send("按原方案重新生成预览")
        snapshot = self.ws.produce.call_args.args[2]
        self.assertEqual(snapshot["mode"], "preview")
        self.assertNotIn("prepare_storyboard_frames", snapshot)

    def test_recall_selected_plan_after_retake_and_restore(self):
        self.register_job("first")
        self.register_job("second", candidate=True)
        self.assertEqual(self.send("查看分镜")["payload"]["script"], "first")
        self.assertEqual(self.send("查看刚才的分镜")["payload"]["script"], "second")
        self.send("采用第二版")
        self.assertEqual(self.send("查看剧本")["payload"]["script"], "second")
        self.send("恢复首版")
        self.assertEqual(self.send("查看剧本和分镜")["payload"]["script"], "first")
        self.ws.produce.assert_not_called()

    def test_legacy_plan_message_without_stored_plan(self):
        self.register_job("legacy")
        with self.ws.db() as db:
            db.execute("UPDATE jobs SET plan=NULL WHERE id='legacy'")
        self.assertEqual(self.send("查看分镜")["payload"]["script"], "legacy")

    def test_new_production_shows_current_plan_while_busy(self):
        self.register_job("finished")
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='rendering' WHERE id=?", (self.pid,))
            note(db, self.pid, "assistant", "正在拍摄", "plan", {"script": "working"})
        self.assertEqual(self.send("查看分镜")["payload"]["script"], "working")

    def test_export_checks_files_for_requested_version_only(self):
        data = self.register_job("first")
        self.register_job("second")
        (self.directory / "second-cover.bin").write_bytes(b"modified")
        reply = self.send("导出第一版")
        self.assertEqual(reply["kind"], "export")
        receipt = reply["payload"]["export_receipt"]
        self.assertEqual(receipt["job"], "first")
        self.assertEqual(receipt["sha256"], {k: data[k]["sha256"] for k in ("video", "cover", "title_file")})
        rejected = self.send("导出这一版")
        self.assertEqual(rejected["kind"], "error")
        self.assertIn("封面", rejected["text"])
        (self.directory / "first-title_file.bin").unlink()
        missing = self.send("导出第一版")
        self.assertEqual(missing["kind"], "error")
        self.assertIn("标题", missing["text"])
        self.ws.produce.assert_not_called()

    def test_export_distinguishes_preview_from_incomplete_film(self):
        self.register_job("incomplete", omit=("cover",))
        self.register_job("preview", "preview")
        self.assertEqual(self.send("导出第一版")["kind"], "error")
        self.assertEqual(self.send("导出第二版")["kind"], "export")
        (self.directory / "preview-video.bin").write_bytes(b"modified")
        self.assertEqual(self.send("导出第二版")["kind"], "error")
        self.ws.produce.assert_not_called()

    def test_estimate_uses_only_same_creator_mode_and_trial_format(self):
        unknown = "首次运行，耗时待测。"
        with self.ws.db() as db:
            self.assertEqual(preview_estimate(db, self.pid), unknown)
            self.assertEqual(preview_estimate(db, self.pid, 4), unknown)
            db.execute("UPDATE projects SET reference_id='upload' WHERE id=?", (self.pid,))
            self.assertEqual(preview_estimate(db, self.pid), unknown)
            db.execute("UPDATE projects SET reference_id=NULL,shots=? WHERE id=?", (encode(["test"]), self.pid))
            db.execute("INSERT INTO profiles VALUES ('someone','另一个用户')")
            db.execute("INSERT INTO projects(id,owner,title,status,updated) VALUES('other','someone','x','draft','0')")
            insert_job(db, self.pid, "old", {"mode": "preview", "video_model": "auto"})
            db.execute("UPDATE jobs SET state='complete',created='2025-01-01T00:00:00' WHERE id='old'")
            note(db, self.pid, "assistant", "完成", "video", {"job": "old"})
            db.execute("UPDATE messages SET created='2025-01-01T00:04:30' WHERE kind='video'")
            self.assertIn("4 分 30 秒", preview_estimate(db, self.pid))
            self.assertEqual(preview_estimate(db, "other"), unknown)
            self.assertEqual(preview_estimate(db, self.pid, 4), unknown)
            self.assertEqual(preview_estimate(db, self.pid, 1, [{"role": "user", "content": "全片使用 H3"}]), unknown)
            db.execute("UPDATE jobs SET plan=? WHERE id='old'", (encode({"shots": [{"compat_trial": [384,512,22]}]}),))
            self.assertEqual(preview_estimate(db, self.pid), unknown)
            with patch("videoengine.app.compat07.requested_trial", return_value=[384,512,22]):
                self.assertIn("4 分 30 秒", preview_estimate(db, self.pid))
            with patch("videoengine.app.compat07.requested_trial", side_effect=ValueError):
                self.assertEqual(preview_estimate(db, self.pid), unknown)
            db.execute("UPDATE jobs SET plan=NULL, created='incomplete record' WHERE id='old'")
            self.assertEqual(preview_estimate(db, self.pid), unknown)

    def test_named_film_button_after_still_edit_never_selects_a_frame(self):
        self.register_job("first")
        self.register_job("second", candidate=True)
        with self.ws.db() as db:
            note(db, self.pid, "assistant", "首帧候选", "frame_candidate", {"shot": 1, "version": 2})
        message = self.send("采用第2版成片")
        self.assertEqual(message["kind"], "saved_video")
        self.assertEqual(message["payload"]["job"], "second")
        self.assertTrue(message["payload"]["selected"])
