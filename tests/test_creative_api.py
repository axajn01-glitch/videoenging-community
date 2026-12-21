"""Actual router, terms receipts and isolated SQLite projects. No network or generation."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from videoengine.app import Workspace, note
from videoengine import ve_params
from test_workspace import _FileClient


def register_test_film(ws, db, project, job, shots, cuts):
    """Register tiny legacy assets for a routing test, without rendering."""
    folder = ws.home / "projects" / project / "productions" / job
    folder.mkdir(parents=True)
    def asset(name, kind, value):
        f = folder / name
        f.write_text(value, encoding="utf8")
        return ws.register(db, project, f, kind, name)
    for item in shots:
        n = item["index"]
        item["video"] = asset(f"{n}.mp4", "video", f"clip {n}")
        item["first_frame"] = asset(f"{n}.png", "first_frame", f"opening {n}")
    return dict(video=asset("rough.mp4", "video", job),
                receipt=asset("edit.json", "receipt", json.dumps({"shots": cuts})))


class CreativeRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "workspace")
        self.client = _FileClient(self.ws.application())
        self.headers = {"Origin": self.client.origin, "X-VE-Profile": "default"}
        inventory = patch.object(ve_params, "_inventory", return_value={"wan", "h3", "qwen"})
        self.inventory = inventory.start()
        self.addCleanup(inventory.stop)
        # Only inspect the job snapshot at the dispatch boundary.
        dispatch = patch.object(self.ws, "produce", new_callable=AsyncMock)
        self.worker = dispatch.start()
        self.addCleanup(dispatch.stop)
        await self.consent()
        self.pid = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        self.url = "/api/projects/" + self.pid

    async def consent(self, accept=True, territory="allowed", status=200):
        data = dict(profile="default", version=self.ws.terms.version, accept=accept, rights=True, territory=territory)
        res = await self.client.post("/api/terms", json=data, headers=self.headers)
        self.assertEqual(res.status, status)

    async def detail(self):
        return await (await self.client.get(self.url, headers=self.headers)).json()

    async def assist(self, action="read", status=200, **body):
        response = await self.client.post(self.url + "/assist", headers=self.headers, json=dict(action=action, **body))
        self.assertEqual(response.status, status, await response.read())
        if status == 200:
            self.assertIn("no-store", response.headers["Cache-Control"])
            return await response.json()

    async def submit(self, text, key, status=202, **extra):
        response = await self.client.post(self.url + "/messages", headers=self.headers,
                                          json=dict(text=text, request_id=key, **extra))
        self.assertEqual(response.status, status, await response.read())
        if self.ws.tasks:
            await asyncio.gather(*tuple(self.ws.tasks))

    def seed(self, *films):
        shots = ["推门", "伸手", "拿杯", "放回"]
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status=?, outline=?, shots=? WHERE id=?",
                       ("completed" if films else "awaiting", "取杯", json.dumps(shots), self.pid))
            note(db, self.pid, "assistant", "分镜", "proposal", dict(outline="取杯", shots=shots))
            for i, job in enumerate(films):
                snapshot = dict(mode="rough_cut", shots=shots, video_model="wan", selected_frames={"3": {"version": 7}},
                                preferences={"aspect_ratio": "横屏", "sound": "无声"})
                plan = dict(shots=[dict(action=text) for text in shots])
                db.execute("INSERT INTO jobs VALUES(?,?,?,?,'complete',NULL,'')",
                           (job, self.pid, json.dumps(snapshot), json.dumps(plan)))
                clips = [dict(index=n, job=job) for n in range(1, 5)]
                cuts = [dict(shot=n, timeline_start=(n-1)*(5-i), timeline_end=n*(5-i)) for n in range(1, 5)]
                assets = register_test_film(self.ws, db, self.pid, job, clips, cuts)
                note(db, self.pid, "assistant", "粗剪", "video",
                     dict(job=job, shots=clips, cuts=cuts, candidate=i>0, **assets))

    async def test_proposal_matches_get_and_rejects_late_save_after_review(self):
        self.seed()
        p, state = await self.detail(), await self.assist()
        self.assertEqual(state["basis"], ["awaiting", p["updated"], p["messages"][-1]["id"], None,
                                          p["continuity"]["token"]])
        change = dict(action="save", token=p["continuity"]["token"], job=None, left=1, right=2,
                      end="推门", start="伸手", decision="confirmed")
        result = await self.client.post(self.url + "/continuity", json=change, headers=self.headers)
        self.assertEqual(result.status, 200)
        await self.assist("save", 409, token=state["token"], payload={"intent": "旧意图"})
        current = await self.assist()
        self.assertEqual(current["basis"][-1], (await result.json())["continuity"]["token"])
        self.assertEqual(current["data"], {})
        self.worker.assert_not_called()

    async def test_origin_user_terms_and_project_isolation(self):
        state = await self.assist()
        for headers, status in [({},403), ({"X-VE-Profile":"default"},403),
                                ({**self.headers,"Origin":"http://example.invalid"},403),
                                ({**self.headers,"X-VE-Profile":"other"},409)]:
            res = await self.client.post(self.url+"/assist", headers=headers, json={"action":"read"})
            self.assertEqual(res.status, status)
        second = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        write = dict(action="save", token=state["token"], payload={"intent": "横移"})
        self.assertEqual((await self.client.post("/api/projects/"+second+"/assist",
                                                 headers=self.headers,json=write)).status,409)
        other = (await (await self.client.post("/api/profiles",json={"name":"第二用户"})).json())["id"]
        self.assertEqual((await self.client.post(self.url+"/assist",json=write,cookies={"ve_profile":other},
                         headers={**self.headers,"X-VE-Profile":other})).status,404)
        await self.assist(**write,status=409)
        write["token"] = (await self.assist())["token"]
        await self.consent(False)
        self.inventory.reset_mock()
        await self.assist(**write,status=403)
        await self.consent(territory="restricted",status=403)
        await self.assist(status=403)
        self.inventory.assert_not_called()
        await self.consent()
        await self.assist(**write,status=409)
        self.assertEqual((await self.assist())["data"], {})
        self.worker.assert_not_called()

    async def test_candidate_notes_stay_on_their_original_timeline_without_adoption(self):
        self.seed("original","alternate")
        active = await self.assist()
        self.assertEqual(active["job"],"original")
        scoped = await self.assist(job="alternate")
        self.assertEqual(scoped["job"],"alternate")
        self.assertEqual(scoped["basis"],active["basis"])
        self.assertEqual(scoped["basis"][-1], (await self.detail())["continuity"]["token"])
        await self.assist(job="unknown",status=400)
        await self.assist(job=None,status=400)
        annotation = dict(job="alternate",shot=3,time=9,offset=1,text="碰到杯柄前停一下")
        data = dict(notes=[annotation],beats={"3":dict(duration=4,rows=[dict(text="停一下",end=4)])})
        params = dict(job="alternate",token=scoped["token"])
        await self.assist("save",409,token=active["token"],job="alternate",payload=data)
        await self.assist("save",400,**params,payload=dict(data,intent="误改意图"))
        await self.assist("save",400,**params,payload={"notes":[dict(annotation,job="original")]})
        await self.assist("save",400,**params,payload={"notes":[dict(annotation,time=12,offset=4)]})
        await self.assist("memory",400,**params,payload={"mode":"pause","paused":True})
        saved = await self.assist("save",**params,payload=data)
        self.assertEqual(saved["data"], data)
        self.assertEqual((await self.assist())["data"],{})
        self.assertEqual((await self.detail())["active_version_job"], "original")
        with self.ws.db() as db:
            note(db,self.pid,"assistant","采用","saved_video",dict(job="alternate",selected=True))
        self.assertEqual((await self.assist())["data"],data)
        await self.assist("save",409,token=saved["token"],job="alternate",payload={})
        self.worker.assert_not_called()

    async def settings(self, model):
        payload = dict(models={"粗剪":model}, defaults={"aspect_ratio":"竖屏"},
                       project={"aspect_ratio":"横屏","sound":"无声"}, muted=[],forget=[])
        return await self.assist("settings",token=(await self.assist())["token"],payload=payload)

    async def test_stale_model_rolls_back_confirmation_and_retry_uses_exact_choice(self):
        self.seed()
        settings = await self.settings("h3")
        self.assertEqual(settings["prefs"]["effective"], {"aspect_ratio":"横屏","sound":"无声"})
        self.assertEqual((await self.detail())["preferences"], settings["prefs"])
        before = await self.detail()
        self.inventory.return_value = {"wan"}
        await self.submit("确认开拍","one",409)
        self.assertEqual(await self.detail(),before)
        self.worker.assert_not_called()
        self.inventory.return_value = {"wan","h3"}
        await self.submit("确认开拍","one")
        self.worker.assert_awaited_once()
        snapshot = self.worker.await_args.args[2]
        self.assertEqual(snapshot["video_model"],"h3")
        self.assertEqual(snapshot["preferences"],settings["prefs"]["effective"])

    async def test_retake_keeps_candidate_source_instead_of_reapplying_panel(self):
        self.seed("original","alternate")
        await self.settings("h3")
        detail = await self.detail()
        target = dict(job="alternate", shot=3, token=detail["versions"][1]["director_shots"][2]["token"])
        await self.submit("慢慢拿起杯子。","pickup",director=target)
        self.worker.assert_awaited_once()
        snapshot = self.worker.await_args.args[2]
        self.assertEqual(snapshot["video_model"],"wan")
        self.assertEqual(snapshot["source_job"],"alternate")
        self.assertEqual(snapshot["selected_frames"],{"3":{"version":7}})
        self.assertEqual(snapshot["pickup_indices"],[3])
        self.assertEqual(snapshot["preferences"],{"aspect_ratio":"横屏","sound":"无声"})
