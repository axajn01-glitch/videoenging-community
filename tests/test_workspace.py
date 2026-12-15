"""Workspace routing regressions using temporary files and no model services."""
import asyncio
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from PIL import Image

from videoengine.app import Workspace, note, requested_film_model
from videoengine.offline_loop import FileEventLoop


class _Reply:
    def __init__(self, response):
        self.status = response.status
        self.headers = response.headers
        self.response = response

    async def read(self):
        return self.response.body or b""

    async def json(self):
        return json.loads(await self.read())


class _FileClient:
    """Dispatch through the real aiohttp router in file-only CI. No socket or browser."""
    origin = "http://127.0.0.1:8190"

    def __init__(self, app):
        self.app = app
        app.freeze()

    async def _request(self, method, path, *, headers=None, cookies=None, data=b"", document=None):
        fields = {"Host": "127.0.0.1:8190", **(headers or {})}
        if cookies:
            fields["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        if document is not None:
            fields["Content-Type"] = "application/json"
            data = json.dumps(document).encode()
        payload = Mock(at_eof=lambda: not data, readany=AsyncMock(side_effect=[data, b""]))
        request = make_mocked_request(method, path, fields, loop=asyncio.get_running_loop(), payload=payload)
        try:
            return _Reply(await self.app._handle(request))
        except web.HTTPException as error:
            return _Reply(error)

    async def get(self, path, **kwargs):
        return await self._request("GET", path, **kwargs)

    async def post(self, path, *, json=None, **kwargs):
        return await self._request("POST", path, document=json, **kwargs)


class WorkspaceRouting(unittest.IsolatedAsyncioTestCase):
    def test_explicit_film_model_scope_and_later_changes(self):
        self.assertEqual(requested_film_model(["女孩读到一份 H3 资料。"]), "auto")
        self.assertEqual(requested_film_model(["本片全部镜头使用 MiniMax H3。", "全片改用 Wan2.2-TI2V-5B。"]), "wan")
        self.assertEqual(requested_film_model(["所有镜头采用 H3。", "全片使用自动选择。"]), "auto")

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Workspace(Path(temporary.name) / "workspace")
        app = self.workspace.application()
        if isinstance(asyncio.get_running_loop(), FileEventLoop):
            self.client = _FileClient(app)
            origin = self.client.origin
        else:
            self.client = TestClient(TestServer(app, host="127.0.0.1"))
            await self.client.start_server()
            self.addAsyncCleanup(self.client.close)
            origin = str(self.client.make_url("/").origin())
        for name in ("planner.discuss", "planner.plan", "media.render"):
            stub = patch(f"videoengine.{name}")
            setattr(self, name.split(".")[-1], stub.start())
            self.addCleanup(stub.stop)
        self.discuss.return_value = {
            "ready": True, "reply": "这版安排好了。", "outline": "窗边的白猫转头。",
            "shots": ["白猫面朝镜头，再向画面右侧转头。"],
        }
        self.plan.return_value = {
            "script": "窗边。猫转头。", "segments": [{"text": "窗边。"}],
            "shots": [{"title": "转头", "visual_prompt": "白猫正面对着镜头", "motion_prompt": "向右转头"}],
        }
        self.render.side_effect = self.finish_media
        state = await (await self.client.get("/api/profiles")).json()
        consent = await self.client.post(
            "/api/terms", headers={"Origin": origin},
            json={"profile": state["active"], "version": state["terms"]["version"],
                  "accept": True, "territory": "allowed", "rights": True},
        )
        self.assertEqual(consent.status, 200)
        self.assertIs((await consent.json())["accepted"], True)
        result = await self.client.post("/api/projects")
        self.assertEqual(result.status, 201)
        self.pid = (await result.json())["id"]
        self.route = f"/api/projects/{self.pid}"

    @staticmethod
    def finish_media(shot, output, reference, progress):
        # The workspace registers returned files. Only their paths and bytes matter here.
        files = {kind: f"fixture-{kind}.bin" for kind in ("reference", "first_frame", "video", "receipt")}
        for kind, name in files.items():
            (output / name).write_bytes(kind.encode())
        return files

    async def submit(self, text, key):
        response = await self.client.post(self.route + "/messages", json={"text": text, "request_id": key})
        await response.read()
        return response.status

    async def settle(self):
        if self.workspace.tasks:
            await asyncio.wait_for(asyncio.gather(*tuple(self.workspace.tasks)), timeout=10)

    async def propose(self, text="拍一镜白猫在窗边转头。"):
        self.assertEqual(await self.submit(text, "idea"), 202)
        await self.settle()

    async def test_conditional_progress_only_for_unchanged_busy_owned_project(self):
        with self.workspace.db() as db:
            db.execute("UPDATE projects SET status='rendering' WHERE id=?", (self.pid,))
        first = await self.client.get(self.route)
        self.assertEqual(first.status, 200)
        tag = {"If-None-Match": first.headers["ETag"]}
        await first.read()
        with patch.object(self.workspace, "snapshot", side_effect=AssertionError("redundant snapshot")):
            same = await self.client.get(self.route, headers=tag)
            self.assertEqual(same.status, 304)
            self.assertEqual(await same.read(), b"")
            denied = await self.client.get(self.route, headers=tag, cookies={"ve_profile": "missing"})
            self.assertEqual(denied.status, 403)
        with self.workspace.db() as db:
            note(db, self.pid, "assistant", "处理中")
        changed = await self.client.get(self.route, headers=tag)
        self.assertEqual((await changed.json())["messages"][-1]["text"], "处理中")
        tag = {"If-None-Match": changed.headers["ETag"]}
        with self.workspace.db() as db:
            db.execute("UPDATE messages SET text='已更新' WHERE project=?", (self.pid,))
        changed = await self.client.get(self.route, headers=tag)
        self.assertEqual((await changed.json())["messages"][-1]["text"], "已更新")
        tag = {"If-None-Match": changed.headers["ETag"]}
        with self.workspace.db() as db:
            db.execute("UPDATE projects SET status='failed' WHERE id=?", (self.pid,))
        finished = await self.client.get(self.route, headers=tag)
        self.assertNotIn("ETag", finished.headers)
        self.assertEqual((await finished.json())["status"], "failed")

    async def upload(self, color):
        buf = io.BytesIO()
        Image.new("RGB", (3, 2), color).save(buf, format="PNG")
        response = await self.client.post(self.route + "/reference", data=buf.getvalue())
        self.assertEqual(response.status, 201)
        return (await response.json())["id"]

    def jobs(self):
        with self.workspace.db() as db:
            return db.execute("SELECT id,state,snapshot FROM jobs WHERE project=? ORDER BY rowid", (self.pid,)).fetchall()

    async def fail_after_submission(self):
        first_asset = await self.upload("orange")
        await self.propose()

        def lost_response(shot, output, reference, progress):
            (output / "video-job.json").write_text(
                json.dumps({"state": "outcome_unconfirmed", "prompt_id": "existing-local-submission"}),
                encoding="utf-8",
            )
            raise TimeoutError("Test renderer lost its response")

        self.render.side_effect = lost_response
        with self.assertLogs(level="ERROR"):
            self.assertEqual(await self.submit("按这个拍", "confirm"), 202)
            await self.settle()
        first_job, = self.jobs()
        self.assertEqual(first_job["state"], "failed")
        self.render.side_effect = self.finish_media
        return first_asset, first_job["id"]

    async def test_mixed_intent_and_revision_reach_planner_with_user_last(self):
        text = "以后都用竖屏，这条拍一只白猫在窗边转头。"
        await self.propose(text)
        history, prefs = self.discuss.call_args.args
        self.assertEqual(history, [{"role": "user", "content": text}])
        self.assertEqual(prefs["aspect_ratio"], "竖屏")
        project = await (await self.client.get(self.route)).json()
        self.assertTrue(any(m["role"] == "assistant" and m["kind"] == "preference" for m in project["messages"]))

        revision = "改成向画面左侧转头，其他都保留。"
        self.assertEqual(await self.submit(revision, "revision"), 202)
        await self.settle()
        history, _ = self.discuss.call_args.args
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "user"])
        self.assertEqual(history[-1]["content"], revision)
        proposal = self.discuss.return_value
        self.assertIn(proposal["outline"], history[1]["content"])
        for shot in proposal["shots"]:
            self.assertIn(shot, history[1]["content"])
        self.plan.assert_not_called()
        self.render.assert_not_called()

    async def test_replayed_confirmation_only_dispatches_one_production(self):
        await self.propose()
        statuses = await asyncio.gather(self.submit("按这个拍", "confirm"), self.submit("按这个拍", "confirm"))
        self.assertCountEqual(statuses, [200, 202])
        await self.settle()
        self.assertEqual(await self.submit("按这个拍", "confirm"), 200)
        self.assertEqual([row["state"] for row in self.jobs()], ["complete"])
        self.plan.assert_called_once()
        self.render.assert_called_once()

    async def test_first_frame_candidates_share_confirmed_parent_and_motion_binds_named_version(self):
        def write_image(folder, color):
            path = folder / "candidate.png"
            Image.new("RGB", (48, 64), color).save(path)
            return path

        def edited(ref, instruction, folder, progress):
            self.assertEqual(ref.read_bytes(), original.read_bytes())
            return write_image(folder, "green" if "中景" in instruction else "blue")

        with patch("videoengine.first_frame_ming", create=True) as ming, patch("videoengine.first_frame_editor", create=True) as editor:
            ming.generate.side_effect = lambda prompt, folder, progress, **opts: write_image(folder, "red")
            editor.edit.side_effect = edited
            self.assertEqual(await self.submit("生成首帧：女孩坐在窗边，红杯放在左侧。", "frame-idea"), 202)
            await self.settle()
            self.assertEqual(await self.submit("生成首帧：女孩坐在窗边，红杯放在左侧。", "frame-idea"), 200)
            original = ming.generate.call_args.args[1] / "candidate.png"
            self.assertEqual(await self.submit("确认第1镜首帧第1版", "adopt"), 202)
            for idx, direction in enumerate(("拉远到中景", "将杯柄转向女孩自己的左手，指尖仍与杯柄有空隙")):
                self.assertEqual(await self.submit(direction, f"edit-{idx}"), 202)
                await self.settle()
            ming.generate.assert_called_once()
            self.assertEqual(editor.edit.call_count, 2)
            frames = (await (await self.client.get(self.route)).json())["first_frames"]
            self.assertEqual([f["selected"] for f in frames], [True, False, False])
            self.assertEqual([f["source"]["image"]["id"] for f in frames[1:]], [frames[0]["image"]["id"]] * 2)
            self.assertEqual(await self.submit("用第1镜首帧第2版拍动：听铃后转向右边。", "animate"), 202)
            await self.settle()
            shot, _, bound, _ = self.render.call_args.args
            self.assertEqual(shot["selected_frame"]["image"], frames[1]["image"])
            self.assertEqual(shot["motion_prompt"], "听铃后转向右边")
            self.assertEqual(shot["video_model"], "h3")
            self.assertEqual(bound.read_bytes(), (editor.edit.call_args_list[0].args[2] / "candidate.png").read_bytes())
            state = await (await self.client.get(self.route)).json()
            self.assertEqual(state["status"], "completed")
            self.assertEqual([f["selected"] for f in state["first_frames"]], [False, True, False])
            self.assertEqual(state["messages"][-1]["payload"]["selected_frame"]["version"], 2)
            self.plan.assert_not_called()

    async def test_first_frame_generation_after_proposal_and_failed_edit_preserves_selection(self):
        await self.propose()
        with patch("videoengine.first_frame_ming", create=True) as ming, patch("videoengine.first_frame_editor", create=True) as editor:
            def generated(prompt, folder, progress, **opts):
                self.assertIn("白猫", prompt)
                path = folder / "first.png"
                Image.new("RGB", (48, 64)).save(path)
                return path
            ming.generate.side_effect = generated
            await self.submit("生成首帧", "gen")
            await self.settle()
            await self.submit("确认首帧", "selection")
            editor.edit.side_effect = RuntimeError("编辑模型离线")
            with self.assertLogs(level="ERROR"):
                await self.submit("拉远到中景", "edit")
                await self.settle()
            state = await (await self.client.get(self.route)).json()
            self.assertEqual(state["status"], "failed")
            self.assertIn("编辑模型离线", state["messages"][-1]["text"])
            self.assertTrue(state["first_frames"][0]["selected"])
            self.assertEqual(len(state["first_frames"]), 1)

    async def test_same_person_rebinds_pixels_then_replaces_only_the_requested_opening(self):
        scenes = ["人物躺在沙滩上", "镜头缓慢推进至人物身旁"]
        self.discuss.return_value.update(outline="海滩", shots=scenes)
        self.plan.return_value.update(title="海滩", references={"character": "person"}, shots=[
            dict(title=s, confirmed_shot=s, start_state="The man lies on the beach", end_state=s,
                 reference_roles=["character"], segment_index=1, visual_prompt="a man", motion_prompt=s)
            for s in scenes])
        await self.propose("海滩上休息，两个镜头")

        def picture(folder, color):
            path = folder / "frame.png"
            Image.new("RGB", (48, 64), color).save(path)
            return path

        def assemble(plan, sources, dest, **options):
            files = dict(video="rough.mp4", cover="cover.jpg", title="title.txt", receipt="edit.json")
            for name in files.values():
                (dest / name).write_text('{"shots":[{"timeline_start":0},{"timeline_start":5}]}')
            return files

        with patch("videoengine.first_frame_ming.generate") as make, patch("videoengine.first_frame_editor.edit") as edit:
            make.side_effect = lambda prompt, folder, progress, **opts: picture(folder, "red")
            edit.side_effect = lambda ref, prompt, folder, progress: picture(folder, "blue")
            await self.submit("生成第1镜首帧", "master")
            await self.settle()
            await self.submit("生成第2镜首帧，跟第1镜同人物", "no-selection")
            await self.settle()
            make.assert_called_once()
            edit.assert_not_called()
            await self.submit("确认第1镜首帧第1版", "confirmed")
            await self.submit("生成第2镜首帧，竖版，跟1镜能够串联", "link")
            await self.settle()
            master = make.call_args.args[1] / "frame.png"
            self.assertEqual(edit.call_args.args[0], master)
            self.assertIn("竖版", edit.call_args.args[1])
            await self.submit("确认第2镜首帧第1版", "old")
            self.render.side_effect = lambda shot, dest, ref, progress, **opts: self.finish_media(shot, dest, ref, progress)
            with patch("videoengine.editing.assemble", side_effect=assemble):
                await self.submit("按这个拍", "film")
                await self.settle()
            self.assertTrue(self.plan.call_args.kwargs["has_confirmed_frame"])
            original = (await (await self.client.get(self.route)).json())["active_version_job"]
            self.assertTrue(original)
            edit.side_effect = lambda ref, prompt, folder, progress: picture(folder, "green")
            await self.submit("修改第 2 镜首帧，跟第1镜同人物", "correct")
            await self.settle()
            self.assertEqual(edit.call_args.args[0], master)
            self.assertIn("镜头缓慢推进", edit.call_args.args[1])
            replacement = edit.call_args.args[2] / "frame.png"
            state = await (await self.client.get(self.route)).json()
            self.assertEqual([v["selected"] for v in state["first_frames"]], [True, True, False])
            self.assertEqual(state["first_frames"][-1]["source"]["shot"], 1)
            await self.submit("确认第2镜首帧第2版", "select-correction")

        self.render.reset_mock()
        with patch("videoengine.editing.assemble_revision", side_effect=assemble) as revision, patch(
                "videoengine.planner.action_prompt") as rewrite:
            await self.submit("只重拍第2镜，用当前已确认的首帧", "replace")
            await self.settle()
        rewrite.assert_not_called()
        self.render.assert_called_once()
        shot, _, source, _ = self.render.call_args.args
        self.assertEqual((shot["sequence_index"], shot["selected_frame"]["version"]), (2, 2))
        self.assertEqual(source, replacement)
        self.assertNotIn("retake_source", self.render.call_args.kwargs)
        self.assertIsNone(self.render.call_args.kwargs["previous_video"])
        self.assertEqual(revision.call_args.kwargs["changed_indices"], [2])
        state = await (await self.client.get(self.route)).json()
        self.assertEqual(state["active_version_job"], original)
        self.assertEqual(len(state["versions"]), 2)

    async def test_multi_shot_retry_keeps_sources_and_exports_the_completed_cut(self):
        def first_image(prompt, folder, progress, **kwargs):
            path = folder / "first-frame.png"
            Image.new("RGB", (48, 64), "navy").save(path)
            import hashlib
            (folder / "receipt.json").write_text(json.dumps({"seed": 1, "prompt_id": "fixture-ming",
                "sha256":hashlib.sha256(path.read_bytes()).hexdigest()}),encoding="utf8")
            return path
        def next_image(reference, prompt, folder, progress):
            self.assertEqual(reference.name, "first-frame.png")
            path = folder / "edited.png"
            Image.new("RGB", (48, 64), "blue").save(path)
            return path
        generate = patch("videoengine.first_frame_ming.generate", side_effect=first_image)
        edit_image = patch("videoengine.first_frame_editor.edit", side_effect=next_image)
        # This resume fixture uses tiny byte tokens for video. Actual decoded-cut
        # carry-forward is exercised with real videos by test_cut_continuity.
        cut_frames = patch("videoengine.cut_continuity.extract", return_value=None)
        cut_frames.start()
        self.addCleanup(cut_frames.stop)
        made, edited = generate.start(), edit_image.start()
        self.addCleanup(generate.stop)
        self.addCleanup(edit_image.stop)
        self.discuss.return_value["shots"] = ["快递员走到门口。", "快递员轻轻敲门。"]
        shots = [dict(title=text, start_state="站在门前", end_state=text, reference_roles=["character", "style"],
                      segment_index=1, visual_prompt="蓝制服快递员", motion_prompt=text)
                 for text in self.discuss.return_value["shots"]]
        self.plan.return_value.update(title="来客", shots=shots, references={"character":"蓝制服","style":"日光"})
        await self.propose("本片全部镜头使用 H3。拍两镜快递员敲门的短片。")
        attempts = []
        def render(shot, dest, reference, progress, *, previous_video, reaction_end_reference=None):
            index = shot["sequence_index"]
            self.assertEqual(shot["video_model"], "h3")
            if index == 2:
                self.assertTrue(reference.is_file())
                self.assertIsNone(previous_video)
                if not attempts:
                    attempts.append(dest)
                    (dest / "video-job.json").write_text('{"state":"failed"}')
                    raise ValueError("测试任务失败")
            return self.finish_media(shot, dest, reference, progress)
        self.render.side_effect = render
        def assemble(plan, sources, dest, **kwargs):
            self.assertEqual(len(sources), 2)
            files = dict(video="rough.mp4", cover="cover.jpg", title="title.txt", receipt="edit.json")
            for name in files.values():
                (dest / name).write_text('{"shots":[{"timeline_start":0},{"timeline_start":5}]}')
            return files
        with patch("videoengine.editing.assemble", side_effect=assemble):
            with self.assertLogs(level="ERROR"):
                await self.submit("按这个拍", "first")
                await self.settle()
            state = await (await self.client.get(self.route)).json()
            self.assertEqual(state["resume"], {"job": self.jobs()[0]["id"], "state": "failed", "completed": [1],
                                               "total": 2, "next_shot": 2})
            first_source = attempts[0].parent / "01" / "fixture-video.bin"
            saved_bytes = first_source.read_bytes()
            first_source.write_bytes(b"changed")
            with self.assertLogs(level="ERROR"):
                await self.submit("继续制作", "corrupt")
                await self.settle()
            self.assertEqual(self.jobs()[0]["state"], "failed")
            self.assertEqual(self.render.call_count, 2)
            first_source.write_bytes(saved_bytes)
            responses = await asyncio.gather(self.submit("继续制作", "retry"), self.submit("继续制作", "retry"))
            self.assertCountEqual(responses, [200, 202])
            await self.settle()
            self.assertEqual([call.args[0]["sequence_index"] for call in self.render.call_args_list], [1, 2, 2])
        job, = self.jobs()
        self.assertEqual(job["state"], "complete")
        self.assertEqual(json.loads(job["snapshot"])["video_model"], "h3")
        self.assertTrue((attempts[0] / "video-job.json").is_file())
        self.assertTrue((attempts[0] / "attempt-02").is_dir())
        self.assertEqual(self.plan.call_count, 1)
        await self.submit("导出这一版", "export")
        p = await (await self.client.get(self.route)).json()
        self.assertEqual([m["payload"]["index"] for m in p["messages"] if m["kind"] == "shot_ready"], [1, 2])
        made.assert_called_once()
        edited.assert_called_once()
        first_frame, second_frame = p["first_frames"]
        self.assertEqual(first_frame["origin"], "production_plan")
        self.assertTrue(first_frame["selected"] and second_frame["selected"])
        self.assertEqual(second_frame["source"]["image"], first_frame["image"])
        snapshot = json.loads(self.jobs()[0]["snapshot"])
        self.assertEqual(snapshot["selected_frames"]["2"]["image"], second_frame["image"])
        self.assertEqual(snapshot["opening_schedule"], [[1, None], [2, 1]])
        film = next(m["payload"] for m in p["messages"] if m["kind"] == "video")
        exported = p["messages"][-1]["payload"]
        for field in ("video", "title_file", "cover", "receipt"):
            self.assertEqual(exported[field], film[field])
            self.assertEqual((await self.client.get(film[field]["url"])).status, 200)
        self.render.reset_mock()
        with patch("videoengine.editing.assemble", side_effect=assemble), patch(
            "videoengine.planner.action_prompt", return_value={"i2v_motion_prompt":"Knock on the door."}
        ) as translate:
            await self.submit("按原分镜补拍第二镜。手指关节要碰到门。", "pickup")
            await self.settle()
        self.render.assert_called_once()
        self.assertEqual(self.render.call_args.args[0]["sequence_index"], 2)
        self.assertEqual(translate.call_args.args[0]["pickup_note"], "手指关节要碰到门。")
        version = await (await self.client.get(self.route)).json()
        films = [m["payload"] for m in version["messages"] if m["kind"] == "video"]
        self.assertEqual(len(films), 2)
        self.assertEqual(films[0]["shots"][0]["video"], films[1]["shots"][0]["video"])
        self.assertNotEqual(films[0]["shots"][1]["video"]["id"], films[1]["shots"][1]["video"]["id"])
        with patch("videoengine.editing.assemble", side_effect=assemble) as edit, patch(
            "videoengine.planner.action_prompt", return_value={"i2v_motion_prompt": "The courier knocks."}
        ):
            await self.submit("按原分镜补拍第二镜。以第1版为底片，全片统一水平镜像构图。", "alternate")
            await self.settle()
        self.assertTrue(edit.call_args.args[0]["horizontal_flip"])
        self.assertEqual(json.loads(self.jobs()[-1]["snapshot"])["source_job"], films[0]["job"])

    async def test_retry_with_original_reference_resumes_existing_job_and_plan(self):
        first_asset, first_id = await self.fail_after_submission()
        self.assertEqual(await self.submit("重试", "retry"), 202)
        await self.settle()
        job, = self.jobs()
        self.assertEqual((job["id"], job["state"]), (first_id, "complete"))
        self.assertEqual(json.loads(job["snapshot"])["reference_id"], first_asset)
        first, retry = self.render.call_args_list
        self.assertEqual(first.args[1:3], retry.args[1:3])  # same production directory and adopted image
        self.plan.assert_called_once()

    async def test_retry_after_replacing_reference_binds_new_job_and_preserves_failed_one(self):
        first_asset, first_id = await self.fail_after_submission()
        replacement = await self.upload("blue")
        self.assertEqual(await self.submit("重试", "retry"), 202)
        await self.settle()
        old, new = self.jobs()
        self.assertEqual((old["id"], old["state"]), (first_id, "failed"))
        self.assertEqual(new["state"], "complete")
        self.assertNotEqual(new["id"], first_id)
        self.assertEqual([json.loads(row["snapshot"])["reference_id"] for row in (old, new)], [first_asset, replacement])
        first, retry = self.render.call_args_list
        self.assertNotEqual(first.args[1], retry.args[1])
        self.assertNotEqual(first.args[2].read_bytes(), retry.args[2].read_bytes())


    async def test_scoped_retake_compares_restores_and_exports_named_candidate(self):
        scenes = ["送件员走近门口", "收件人打开门", "递出包裹"]
        self.discuss.return_value["shots"] = scenes
        self.plan.return_value.update(title="送件", references={"character": "送件员"}, shots=[
            dict(title=s, start_state="在门口", end_state=s, reference_roles=["character"],
                 segment_index=1, visual_prompt=s, motion_prompt=s) for s in scenes])
        await self.propose("拍一条三镜头送件短片")

        def image_in(folder, color):
            image = folder / "frame.png"
            Image.new("RGB", (48, 64), color).save(image)
            return image

        with patch("videoengine.first_frame_ming", create=True) as ming, patch("videoengine.first_frame_editor", create=True) as editor:
            ming.generate.side_effect = lambda prompt, folder, progress, **opts: image_in(folder, "red")
            editor.edit.side_effect = lambda ref, instruction, folder, progress: image_in(folder, "blue")
            await self.submit("生成第1镜首帧：门外，蓝制服的送件员", "opening")
            await self.settle()
            await self.submit("确认第1镜首帧第1版", "first-selected")
            await self.submit("编辑第2镜首帧，参考第1镜已确认首帧：切到门口中景", "second-edit")
            await self.settle()
            await self.submit("确认第2镜首帧第1版", "second-selected")
            await self.submit("第3镜沿用第1镜已确认首帧", "third-reuses-first")
        state = await (await self.client.get(self.route)).json()
        first_frame, edited_frame, reused_frame = state["first_frames"]
        self.assertTrue(all(x["selected"] for x in state["first_frames"]))
        self.assertEqual(edited_frame["source"]["image"], first_frame["image"])
        self.assertEqual(reused_frame["image"], first_frame["image"])
        self.assertEqual(reused_frame["source"]["shot"], 1)
        self.assertEqual(editor.edit.call_args.args[0].read_bytes(), ming.generate.call_args.args[1].joinpath("frame.png").read_bytes())

        def render(shot, dest, reference, progress, **options):
            self.assertEqual(shot["selected_frame"]["shot"], shot["sequence_index"])
            self.assertEqual(reference.read_bytes(), (editor.edit if shot["sequence_index"] == 2 else ming.generate)
                             .call_args.args[-2].joinpath("frame.png").read_bytes())
            return self.finish_media(shot, dest, reference, progress)

        def assemble(plan, sources, dest, **options):
            files = dict(video="rough.mp4", cover="cover.jpg", title="title.txt", receipt="edit.json")
            for kind, name in files.items():
                (dest / name).write_text(dest.name if kind != "receipt" else json.dumps({
                    "shots": [dict(shot=i, in_frame=1, out_frame_exclusive=81) for i in (1,2,3)]
                }))
            return files

        self.render.side_effect = render
        with patch("videoengine.editing.assemble", side_effect=assemble):
            await self.submit("按这个拍", "film")
            await self.settle()
        first = (await (await self.client.get(self.route)).json())["active_version_job"]
        self.render.reset_mock()
        direction = "只改第三镜。手在碰到包裹前停一下，再接过来。其他镜头用原版。"
        with patch("videoengine.editing.assemble_revision", side_effect=assemble, create=True) as recut, patch(
            "videoengine.planner.action_prompt", return_value={"i2v_motion_prompt": "Pause before contact."}
        ):
            await self.submit(direction, "retake")
            await self.submit(direction, "retake")
            await self.settle()
        self.render.assert_called_once()
        shot = self.render.call_args.args[0]
        self.assertEqual((shot["sequence_index"], shot["retake_range"]), (3, [1, 81]))
        self.assertTrue(self.render.call_args.kwargs["retake_source"].is_file())
        self.assertEqual(recut.call_args.kwargs["source_dir"].name, first)
        self.assertEqual(recut.call_args.kwargs["changed_indices"], [3])
        project = await (await self.client.get(self.route)).json()
        initial, candidate = project["versions"]
        second = candidate["job"]
        self.assertEqual((project["active_version_job"], initial["job"], candidate["source_job"]), (first, first, first))
        self.assertEqual((candidate["active"], candidate["targeted_retake"]), (False, True))
        with patch("videoengine.editing.assemble_revision", side_effect=assemble, create=True), patch(
            "videoengine.planner.action_prompt", return_value={"i2v_motion_prompt": "Pause before contact."}
        ):
            await self.submit(direction, "another-retake")
            await self.settle()
        await self.submit("导出第三镜重拍后的版本", "ambiguous")
        project = await (await self.client.get(self.route)).json()
        third = project["versions"][-1]["job"]
        self.assertIn("版号", project["messages"][-1]["text"])
        await self.submit("还是用上一版", "use-parent")
        project = await (await self.client.get(self.route)).json()
        self.assertEqual(project["messages"][-1]["payload"]["job"], first)
        self.assertEqual(project["active_version_job"], first)
        await self.submit("比较两版", "compare")
        project = await (await self.client.get(self.route)).json()
        self.assertEqual([m["payload"]["job"] for m in project["messages"][-2:]], [first, third])
        await self.submit("恢复上一版", "restore-compared-parent")
        project = await (await self.client.get(self.route)).json()
        self.assertEqual(project["messages"][-1]["payload"]["job"], first)
        self.assertEqual(project["active_version_job"], first)
        for i, (command, expected) in enumerate([
            ("导出第三镜重拍后的版本", third), ("采用第二版", second), ("恢复到第一次看到的粗剪", first),
            ("导出第三镜重拍后的版本", second), ("播放粗剪", first), ("导出这一版", first),
            ("采用第三版", third), ("恢复到第一版", first), ("导出第三镜重拍后的版本", third),
        ]):
            await self.submit(command, f"version-{i}")
            project = await (await self.client.get(self.route)).json()
            self.assertEqual(project["messages"][-1]["payload"]["job"], expected)
            self.assertEqual(project["active_version_job"], second if i == 1 else third if i == 6 else first)
        self.assertEqual(len([j for j in self.jobs() if json.loads(j["snapshot"])["mode"] == "rough_cut"]), 3)


if __name__ == "__main__":
    unittest.main()
