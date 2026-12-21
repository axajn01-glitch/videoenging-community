"""Exercise the cut desk through aiohttp, using only temporary, synthetic media."""
import asyncio
import base64
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_workspace import _FileClient
from videoengine import editing, rolling_cut
from videoengine.app import Workspace, encode, insert_job, note, production_context, uid
from videoengine.recovery import digest, read_json, write_json


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "local FFmpeg tools required")
class CutDeskRoutes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.template = Path(temp.name) / "fixture"
        sources, shots = [], []
        for i, title in enumerate(("开场", "返回"), 1):
            clip = cls.template / "shots" / f"{i:02}" / "clip.mp4"
            clip.parent.mkdir(parents=True)
            editing._ffmpeg("-f", "lavfi", "-i", "testsrc2=size=128x96:rate=16:duration=3",
                            "-vf", "null" if i == 1 else "hflip", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-threads", "1", str(clip))
            sources.append(clip)
            shots.append(dict(title=title, confirmed_shot=title, duration_seconds=2, return_to_opening=i == 2))
        cls.plan = dict(title="色块", shots=shots, segments=[dict(text="移动色块")])
        editing.assemble(cls.plan, sources, cls.template, title=cls.plan["title"], sound="无声")
        music = Path(temp.name) / "click.wav"
        editing._ffmpeg("-f", "lavfi", "-i", "sine=frequency=740:duration=4",
                        "-af", "volume='lt(mod(t+0.4,0.5),0.04)':eval=frame", str(music))
        cls.music = base64.b64encode(music.read_bytes()).decode("ascii")

    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(Path(temp.name) / "workspace")
        self.client = _FileClient(self.ws.application())
        self.produce = self.enterContext(patch.object(self.ws, "produce"))
        self.produce_frame = self.enterContext(patch.object(self.ws, "produce_frame"))
        self.headers = {"Origin": self.client.origin, "X-VE-Profile": "default",
                        "X-Videoengine-Disclosure": "ai-rights-territory-confirmed"}
        consent = await self.client.post("/api/terms", headers=self.headers, json=dict(
            profile="default", version=self.ws.terms.version, accept=True, territory="allowed", rights=True))
        self.assertEqual(consent.status, 200)
        project = await self.client.post("/api/projects", headers=self.headers)
        self.pid, self.job = (await project.json())["id"], uid()
        self.url = f"/api/projects/{self.pid}"
        self.dest = self.ws.home / "projects" / self.pid / "productions" / self.job
        shutil.copytree(self.template, self.dest)
        actions = [s["confirmed_shot"] for s in self.plan["shots"]]
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='completed',shots=? WHERE id=?", (encode(actions), self.pid))
            insert_job(db, self.pid, self.job, dict(mode="rough_cut", shots=actions, selected_frames={},
                                                  preferences={"sound": "无声", "aspect_ratio": "横屏"}))
            db.execute("UPDATE jobs SET state='complete', plan=? WHERE id=?", (encode(self.plan), self.job))
            items = []
            opening = self.ws.register(db, self.pid, self.dest/editing.FILES["cover"], "first_frame", "cover.jpg")
            for i, title in enumerate(actions, 1):
                clip = self.dest / "shots" / f"{i:02}" / "clip.mp4"
                items.append(dict(job=self.job, index=i, title=title, first_frame=opening,
                                  video=self.ws.register(db, self.pid, clip, "video", clip.name)))
            names = dict(editing.FILES)
            names["title_file"] = names.pop("title")
            self.film = dict(job=self.job, title=self.plan["title"], shots=items,
                             production=dict(production_context(db, self.pid), job=self.job, film_version=1),
                             cuts=read_json(self.dest / names["receipt"])["shots"],
                             **self.ws.media_assets(db, self.pid, self.dest, names))
            note(db, self.pid, "assistant", "已完成", "video", self.film)
        self.data = dict(job=self.job, token=(await self.detail())["continuity"]["token"], left=1, right=2)

    async def asyncTearDown(self):
        self.produce.assert_not_called()
        self.produce_frame.assert_not_called()
        self.assertIsNone(self.ws._cut_reader)
        self.assertFalse(self.ws.gpu.locked())
        self.assertFalse(list(self.ws.home.glob(".cut-audio-*")))

    async def detail(self):
        return await (await self.client.get(self.url, headers=self.headers)).json()

    async def request(self, action, status=200, **options):
        body = dict(self.data, action=action, **options)
        response = await self.client.post(self.url + "/cut-desk", headers=self.headers, json=body)
        self.assertEqual(response.status, status, await response.read())
        if status == 200:
            self.assertIn("no-store", response.headers["Cache-Control"])
            return await response.json()

    async def command(self, text):
        response = await self.client.post(self.url + "/messages", headers=self.headers,
                                          json=dict(text=text, request_id=uid()))
        self.assertIn(response.status, (200, 202), await response.read())
        return await self.detail()

    def assert_clean(self):
        with self.ws.db() as db:
            for table, count in (("jobs", 1), ("assets", 7), ("messages", 1)):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], count, table)
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    async def test_shot_diagnosis_uses_real_source_and_never_interprets_unknown_as_missing(self):
        version = (await self.detail())["versions"][0]
        target = dict(job=self.job, shot=1, token=version["director_shots"][0]["token"])
        async def inspect(status=200, **overrides):
            body = dict(target, action="diagnose", **overrides)
            response = await self.client.post(self.url+"/cut-desk",headers=self.headers,json=body)
            self.assertEqual(response.status,status,await response.read())
            if status==200:
                return await response.json()
        with patch("videoengine.action_events.observe", return_value=None):
            first = await inspect()
        self.assertEqual(first["finding"],"unknown")
        self.assertEqual(first["source_sha256"],self.film["cuts"][0]["source_sha256"])
        with patch("videoengine.action_events.observe", return_value=dict(
                kind="cup",start_frame=1,end_frame=47,contact_frame=46)):
            second = await inspect()
        self.assertEqual(second["finding"],"outside")
        self.assertEqual(second["contact"],46)
        await inspect(409,token="old")
        await inspect(409,shot=2)
        await inspect(400,path="foreign.mp4")
        await inspect(400,shot=True)
        self.assertEqual((await self.detail())["versions"],[version])
        (self.dest/"shots/01/clip.mp4").write_bytes(b"changed")
        await inspect(422)

    async def test_scoped_recut_rejects_wrong_job_wrong_shot_and_mixed_commands(self):
        v = (await self.detail())["versions"][0]
        target = dict(job=self.job,shot=2,token=v["director_shots"][1]["token"])
        text = "只重剪第1版第2镜"
        for status, options in (
                (409,dict(shot_recut=dict(target, shot=1))),
                (409,dict(shot_recut=dict(target, job="other"))),
                (409,dict(text="自动重剪第1版全片")),
                (409,dict(text="只重拍第2镜，抬手")),
                (400,dict(director=target)),
                (400,dict(shot_recut=dict(target,source="untrusted")))):
            body = dict(text=text,shot_recut=target,request_id=uid())
            body.update(options)
            response = await self.client.post(self.url+"/messages",headers=self.headers,json=body)
            self.assertEqual(response.status,status,await response.read())
        unbound = await self.client.post(self.url+"/messages",headers=self.headers,
                                         json=dict(text=text, request_id=uid()))
        self.assertEqual(unbound.status, 400)
        self.assertEqual((await self.detail())["versions"],[v])

    async def test_changed_media_before_dispatch_is_rejected_without_any_new_job(self):
        before = await self.detail()
        target = dict(job=self.job,shot=2,token=before["versions"][0]["director_shots"][1]["token"])
        commands = [dict(text="只重剪第1版第2镜",shot_recut=target),
                    dict(text="让色块慢慢往左移动。",director=target),
                    dict(text="自动重剪第1版全片")]
        for name in ("shots/01/clip.mp4","shots/02/clip.mp4","edit.json",editing.FILES["video"],editing.FILES["cover"]):
            path = self.dest / name
            original = path.read_bytes()
            path.write_bytes(b"changed")
            try:
                for body in commands:
                    with self.subTest(name=name,command=body["text"]):
                        response = await self.client.post(self.url+"/messages",headers=self.headers,
                                                          json=dict(body,request_id=uid()))
                        self.assertEqual(response.status,409,await response.read())
                        self.assert_clean()
            finally:
                path.write_bytes(original)
        self.assertEqual((await self.detail())["versions"],before["versions"])

    async def test_inspect_visual_and_music_are_read_only(self):
        bounds = await self.request("inspect")
        self.assertEqual((bounds["cut_frame"], bounds["fps"], bounds["seconds"]), (32, 16, 4))
        self.assertLess(bounds["minimum"], 0)
        self.assertGreater(bounds["maximum"], 0)
        self.assertEqual(bounds["film_url"], self.film["video"]["url"])
        for side, shot in zip(("left", "right"), self.film["shots"]):
            self.assertEqual(bounds[side + "_url"], shot["video"]["url"])
        box = [.1, .1, .7, .7]
        visual = await self.request("visual", left_roi=box, right_roi=box)
        self.assertEqual(visual["metrics"]["regions"], [box, box])
        self.assertNotEqual(visual["left_image"], visual["right_image"])
        beats = await self.request("beats", music=self.music)
        self.assertTrue(beats["beats"])
        self.assertLessEqual(bounds["minimum"], beats["suggestion"])
        self.assertLessEqual(beats["suggestion"], bounds["maximum"])
        self.assert_clean()

    async def test_export_third_keep_first_then_adopt_and_restore(self):
        first_hash = digest(self.dest / editing.FILES["video"])
        second = await self.request("render", offset=1)
        state = await self.detail()
        self.assertEqual(state["active_version_job"], self.job)
        self.data.update(token=state["continuity"]["token"])
        third = await self.request("render", offset=4)
        self.assertEqual((second["number"], third["number"]), (2, 3))
        state = await self.command("导出第3版")
        self.assertEqual(state["active_version_job"], self.job)
        movies = [m["payload"] for m in state["messages"] if m["kind"] == "video"]
        exported = [m["payload"] for m in state["messages"] if m["kind"] == "export"][-1]
        self.assertEqual(exported["export_receipt"]["job"], third["job"])
        with self.ws.db() as db:
            for key in ("video", "cover", "title_file"):
                path = self.ws.verified_asset_path(db, self.pid, exported[key], key)
                self.assertEqual(digest(path), movies[2][key]["sha256"])
                self.assertEqual(exported["export_receipt"]["sha256"][key], movies[2][key]["sha256"])
        self.assertEqual((await self.detail())["active_version_job"], self.job)
        self.assertEqual((await self.command("采用第3版"))["active_version_job"], third["job"])
        self.assertEqual((await self.detail())["active_version_job"], third["job"])
        self.assertEqual((await self.command("恢复到第1版"))["active_version_job"], self.job)
        self.assertEqual(digest(self.dest / editing.FILES["video"]), first_hash)

    async def test_save_export_adopt_restore(self):
        result = await self.request("render", offset=3, music=self.music, gain=.3)
        self.assertEqual(result["number"], 2)
        detail = await self.detail()
        self.assertEqual(detail["active_version_job"], self.job)
        self.assertEqual([v["source_job"] for v in detail["versions"]], [None, self.job])
        first, second = [m["payload"] for m in detail["messages"] if m["kind"] == "video"]
        self.assertEqual(first, self.film)
        self.assertTrue(second["candidate"] and second["music_mix"])
        self.assertEqual(second["video"], result["video"])
        self.assertNotEqual(first["video"]["sha256"], second["video"]["sha256"])
        self.assertEqual(second["rolling_cut"]["new_cut_frame"], 35)
        for shot, key in enumerate(("out_frame_exclusive", "in_frame")):
            self.assertEqual(first["shots"][shot]["video"], second["shots"][shot]["video"])
            self.assertEqual(first["cuts"][shot][key] + 3, second["cuts"][shot][key])
        dest = self.dest.parent / result["job"]
        self.assertEqual(read_json(dest / "release-receipt.json")["source_production"]["job"], self.job)
        self.assertEqual(read_json(dest / editing.FILES["receipt"])["shots"], second["cuts"])
        await self.request("render", 409, offset=3)
        detail = await self.command("导出第2版")
        self.assertEqual(detail["active_version_job"], self.job)
        exported = next(m["payload"] for m in detail["messages"] if m["kind"] == "export")
        self.assertEqual(exported["export_receipt"]["job"], result["job"])
        with self.ws.db() as db:
            for key in ("video", "cover", "title_file"):
                path = self.ws.verified_asset_path(db, self.pid, exported[key], key)
                self.assertEqual(digest(path), second[key]["sha256"])
                self.assertEqual(exported["export_receipt"]["sha256"][key], second[key]["sha256"])
        detail = await self.command("采用第2版")
        self.assertEqual(detail["active_version_job"], result["job"])
        self.data.update(job=result["job"], token=detail["continuity"]["token"])
        self.assertEqual((await self.request("inspect"))["cut_frame"], 35)
        await self.request("render", 422, offset=0, music=self.music)
        self.assertEqual((await self.command("恢复到第1版"))["active_version_job"], self.job)
        self.assertEqual(digest(self.dest / editing.FILES["video"]), first["video"]["sha256"])

    async def test_mixed_candidate_can_branch_without_replaying_the_mix(self):
        result = await self.request("render", offset=2, music=self.music, gain=.3)
        detail = await self.detail()
        original, candidate = detail["versions"]
        self.assertEqual(candidate["rolling_cut"]["new_cut_frame"], 34)
        self.assertTrue(candidate["music_mix"])
        target = dict(job=result["job"], shot=2, token=candidate["director_shots"][1]["token"])
        with patch("videoengine.planner.suggest_shot_action", return_value="色块缓慢滑向左侧。") as suggest:
            plan = await self.client.post(self.url + "/director", headers=self.headers,
                                          json=dict(target, text="让运动慢下来。"))
            self.assertEqual(plan.status, 200, await plan.read())
            self.assertEqual((await plan.json())["suggestion"], "色块缓慢滑向左侧。")
            suggest.assert_called_once()
        self.assertEqual(await self.detail(), detail)
        command = dict(director=target, text="色块缓慢滑向左侧。", request_id=uid())
        # The production worker is substituted. Exercise real version + request binding.
        with patch.object(self.ws, "produce") as worker:
            for status in (202, 200):
                response = await self.client.post(self.url + "/messages", headers=self.headers, json=command)
                self.assertEqual(response.status, status, await response.read())
            if self.ws.tasks:
                await asyncio.gather(*list(self.ws.tasks))
            worker.assert_awaited_once()
            snap = worker.await_args.args[2]
        self.assertEqual(snap["source_job"], result["job"])
        self.assertEqual(snap["pickup_indices"], [2])
        self.assertTrue(snap["targeted_retake"])
        self.assertNotIn("music_mix", snap)
        self.assertNotIn("rolling_cut", snap)
        state = await self.detail()
        self.assertEqual(state["active_version_job"], original["job"])
        self.assertIn("不继承额外配乐", state["messages"][-1]["text"])

    async def test_slip_preview_cancel_fail_and_save(self):
        options = dict(kind="slip", shot=1)
        data = await self.request("inspect", **options)
        self.assertEqual((data["start_frame"], data["end_frame"]), (0, 32))
        self.assertEqual(data["source_url"], self.film["shots"][0]["video"]["url"])
        await self.request("render", 400, **options, offset=2)
        await self.request("render", 422, **options, offset=2, proof="0"*64)
        await self.request("render", 422, **options, offset=17, proof=data["proof"])
        with patch.object(rolling_cut, "_ffmpeg", side_effect=RuntimeError("encode failure")):
            await self.request("render", 422, **options, offset=2, proof=data["proof"])
        self.assert_clean()
        result = await self.request("render", **options, offset=4, proof=data["proof"])
        await self.request("render", 409, **options, offset=4, proof=data["proof"])
        detail = await self.detail()
        self.assertEqual(detail["active_version_job"], self.job)
        version = detail["versions"][-1]
        self.assertEqual(version["changed_indices"], [1])
        self.assertEqual(version["rolling_cut"]["selected_range"], [4, 36])
        self.assertEqual(version["rolling_cut"]["sources"][1]["job"], self.job)
        self.assertEqual(result["number"], 2)

    async def test_assemble_last_slot_from_another_version_revert_and_check_origin(self):
        slip = dict(kind="slip", shot=2)
        proof = (await self.request("inspect", **slip))["proof"]
        result = await self.request("render", **slip, proof=proof, offset=-3)
        state = await self.detail()
        self.data["token"] = state["continuity"]["token"]
        donor = state["versions"][1]
        source = dict(kind="assembly", shot=2, source=result["job"], source_sha256=donor["video_sha256"])
        for bad in (dict(source=uid()), dict(source_sha256="0"*64), dict(shot=1)):
            await self.request("inspect", 422, **dict(source, **bad))
        preview = await self.request("inspect", **source)
        self.assertEqual(preview["source_version"], 2)
        self.assertEqual(preview["take_in"], 13)
        await self.request("render", 400, **source, offset=1, proof=preview["proof"])
        await self.request("render", 422, **source, offset=0, proof="0"*64)
        saved = await self.request("render", **source, offset=0, proof=preview["proof"])
        self.assertEqual(saved["number"], 3)
        detail = await self.detail()
        self.assertEqual(detail["active_version_job"], self.job)
        cut = detail["versions"][-1]["rolling_cut"]
        self.assertEqual(cut["kind"], "assembly")
        self.assertEqual([s["job"] for s in cut["sources"]], [self.job, result["job"]])
        self.assertEqual(cut["selected_range"], [13, 45])
        third = [m["payload"] for m in detail["messages"] if m["kind"]=="video"][-1]
        self.assertEqual(third["shots"][1]["source_job"], result["job"])
        self.assertEqual((await self.command("采用第3版"))["active_version_job"], saved["job"])
        self.assertEqual((await self.command("恢复到第1版"))["active_version_job"], self.job)

    async def test_changed_donor_during_encoding_never_registers_half_a_candidate(self):
        slip = dict(kind="slip", shot=1)
        proof = (await self.request("inspect", **slip))["proof"]
        candidate = await self.request("render", **slip, proof=proof, offset=2)
        state = await self.detail()
        self.data["token"] = state["continuity"]["token"]
        source = dict(kind="assembly", shot=1, source=candidate["job"],
                      source_sha256=state["versions"][1]["video_sha256"])
        preview = await self.request("inspect", **source)
        render = rolling_cut.render
        def changed(*args, **kwargs):
            result = render(*args, **kwargs)
            with (self.dest.parent / candidate["job"] / "edit.json").open("ab") as stale:
                stale.write(b" ")
            return result
        with patch.object(rolling_cut, "render", changed):
            await self.request("render", 422, **source, offset=0, proof=preview["proof"])
        self.assertEqual(len((await self.detail())["versions"]), 2)
        self.assertEqual({p.name for p in self.dest.parent.iterdir()}, {candidate["job"], self.job})

    async def test_malformed_and_out_of_range(self):
        for args in (dict(offset=True), dict(offset=0), dict(offset=1, path="clip.mp4"),
                     dict(offset=2, gain=1.1), dict(offset=2, left=True), dict(offset=1, right=1)):
            with self.subTest(args=args):
                await self.request("render", 400, **args)
        await self.request("visual", 400, left_roi=[0, 0, 1, 1])
        await self.request("render", 422, offset=99)
        await self.request("render", 422, offset=1, music="!bad")
        await self.request("beats", 422, music="YmFk")
        self.assert_clean()

    async def test_request_guards_and_busy_workspace(self):
        url = self.url + "/cut-desk"
        body = dict(self.data, action="render", offset=2)
        response = await self.client.post(url, headers={"Origin": "http://localhost:9001"}, json=body)
        self.assertEqual(response.status, 403)
        response = await self.client.post(url + "?job=x", headers=self.headers, json=body)
        self.assertEqual(response.status, 400)
        response = await self.client.post(url, headers=self.headers, data=b"not-json")
        self.assertEqual(response.status, 400)
        async with self.ws.gpu:
            await self.request("render", 409, offset=2)
        self.assert_clean()

    async def test_cross_project_job_asset_and_profile(self):
        other = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        body = dict(self.data, action="render", offset=2)
        response = await self.client.post(f"/api/projects/{other}/cut-desk", headers=self.headers, json=body)
        self.assertEqual(response.status, 409)
        await self.request("render", 409, job=uid(), offset=2)
        with self.ws.db() as db:
            db.execute("UPDATE assets SET project=? WHERE id=?", (other, self.film["shots"][0]["video"]["id"]))
        await self.request("render", 422, offset=2)
        profile = await self.client.post("/api/profiles", headers=self.headers, json={"name": "乙"})
        user = (await profile.json())["id"]
        response = await self.client.post(self.url + "/cut-desk", headers={"Origin": self.client.origin},
                                          cookies={"ve_profile": user}, json=body)
        self.assertEqual(response.status, 404)
        self.assert_clean()

    async def test_modified_clip_rejected(self):
        with (self.dest / "shots" / "01" / "clip.mp4").open("ab") as clip:
            clip.write(b"changed")
        await self.request("render", 422, offset=2)
        self.assert_clean()

    async def test_directory_collision_never_removes_adopted_files(self):
        with patch("videoengine.app.uid", return_value=self.job):
            await self.request("render", 422, offset=2)
        self.assertEqual(digest(self.dest / editing.FILES["video"]), self.film["video"]["sha256"])
        self.assert_clean()

    async def test_change_during_encode_discards_result(self):
        render = rolling_cut.render

        def stale(*args, **kwargs):
            result = render(*args, **kwargs)
            with self.ws.db() as db:
                db.execute("UPDATE projects SET updated=updated+1 WHERE id=?", (self.pid,))
            return result

        with patch.object(rolling_cut, "render", stale):
            await self.request("render", 409, offset=-2)
        self.assert_clean()

    async def test_failed_receipt_rolls_back_job_assets_and_files(self):
        def failed_write(path, data):
            if path.name == "release-receipt.json":
                raise OSError("simulated disk full")
            write_json(path, data)

        with patch("videoengine.cut_desk.write_json", side_effect=failed_write) as writer:
            await self.request("render", 422, offset=2)
        self.assertEqual(writer.call_args.args[0].name, "release-receipt.json")
        self.assert_clean()
