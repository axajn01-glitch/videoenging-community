"""Draft flow through the real aiohttp router. Isolated SQLite, no inference."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from videoengine import planner, ve_params
from videoengine.app import Workspace, note
from test_workspace import _FileClient


class DraftRoutes(unittest.IsolatedAsyncioTestCase):
    shots = ["女孩坐在沙滩上。", "镜头缓慢推进。"]

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "workspace")
        self.client = _FileClient(self.ws.application())
        self.headers = {"Origin": self.client.origin, "X-VE-Profile": "default"}
        self.enterContext(patch.object(ve_params, "_inventory", return_value={"h3", "wan", "qwen"}))
        self.model = self.enterContext(patch.object(planner, "_complete", return_value={"shots": []}))
        self.produce = self.enterContext(patch.object(self.ws, "produce", new_callable=AsyncMock))
        self.frame = self.enterContext(patch.object(self.ws, "produce_frame", new_callable=AsyncMock))
        await self.consent(True)
        self.pid = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        self.url = "/api/projects/" + self.pid
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='awaiting',outline=?,shots=? WHERE id=?",
                       ("海边小憩", json.dumps(self.shots), self.pid))
            note(db, self.pid, "assistant", "分镜", "proposal", dict(outline="海边小憩", shots=self.shots))
        self.token = (await self.detail())["draft_token"]

    async def asyncTearDown(self):
        self.produce.assert_not_called()
        self.frame.assert_not_called()
        with self.ws.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], getattr(self,"fixture_jobs",0))

    async def consent(self, accept):
        body = dict(profile="default", version=self.ws.terms.version, accept=accept, rights=True, territory="allowed")
        self.assertEqual((await self.client.post("/api/terms", json=body, headers=self.headers)).status, 200)

    async def detail(self):
        return await (await self.client.get(self.url, headers=self.headers)).json()

    async def draft(self, action="open", status=200, **fields):
        body = dict(action=action, token=self.token)
        body.update(fields)
        r = await self.client.post(self.url + "/draft", json=body, headers=self.headers)
        self.assertEqual(r.status, status, await r.read())
        if status == 200:
            self.assertIn("no-store", r.headers["Cache-Control"])
            return await r.json()

    async def send(self, text, key):
        r = await self.client.post(self.url + "/messages", headers=self.headers, json=dict(text=text, request_id=key))
        self.assertIn(r.status, (200, 202), await r.read())
        if self.ws.tasks:
            await asyncio.gather(*tuple(self.ws.tasks))
        return await self.detail()

    async def test_first_brief_echo_stays_pending_and_never_starts_production(self):
        self.pid = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        self.url = "/api/projects/" + self.pid
        self.model.return_value = dict(reply="好的，海边女孩看日落最后起身离开。", ready=False,
                                       outline="", shots=[])
        state = await self.send("拍海边女孩看日落，最后起身离开。", "echo-draft-1")
        self.assertEqual(state["status"], "awaiting")
        self.assertEqual(state["shots"], ["海边女孩看日落。", "女孩起身离开。"])
        msg = state["messages"][-1]
        self.assertEqual(msg["kind"], "proposal")
        self.assertTrue(msg["payload"]["from_instruction"])
        self.model.assert_called_once()

    async def test_motion_hint_is_visible_on_saved_proposal(self):
        first, second = (await self.draft())["history"][-1]["shots"]
        await self.draft("save", label="修改动作", shots=[first, dict(second, text="镜头推进，女孩挥手。")])
        self.model.return_value = {"shots": ["镜头继续推进，女孩挥手道别。"]}
        state = await self.send("继续拍", "echo-hint-1")
        msg = state["messages"][-1]
        self.assertIn("第 2、3 镜动作和运镜相近", msg["text"])
        self.assertEqual(msg["kind"], "proposal")
        self.assertEqual(len(state["shots"]), 3)
        self.model.assert_called_once()

    async def test_satisfied_request_preserves_history_and_next_edit_uses_last_draft(self):
        first, second = (await self.draft())["history"][-1]["shots"]
        text = "暖光下，女孩望向海面。"
        await self.draft("save", label="确定光线", shots=[first, dict(second, text=text)])
        self.token = (await self.detail())["draft_token"]
        before = await self.draft()
        noop = await self.send("第一、二镜都要看见女孩。", "known-actor-1")
        self.model.assert_not_called()
        self.assertEqual(noop["status"], "awaiting")
        self.assertEqual(noop["shots"], [self.shots[0], text])
        self.token = noop["draft_token"]
        self.assertEqual((await self.draft())["history"], before["history"])
        self.model.return_value = {"shots": ["女孩起身离开沙滩。"]}
        updated = await self.send("最后一镜改为她起身，别改光线", "preserve-light-2")
        self.assertEqual(updated["shots"], [self.shots[0], "暖光下，女孩起身。"])
        self.model.assert_called_once()

    async def test_save_history_fork_and_stale_revision(self):
        original = await self.draft()
        self.assertEqual(len(original["history"]), 1)
        base = original["history"][0]["shots"]
        self.assertEqual([s["text"] for s in base], self.shots)
        edit = [base[0], dict(base[1], duration=3.5, text="她眯起眼。")]
        await self.draft("save", label="修改动作", input="换成她眯眼", shots=edit, intentional=[base[1]["id"]])
        await self.draft("save", 409, shots=base)
        self.token = (await self.detail())["draft_token"]
        saved = await self.draft()
        self.assertEqual(saved["history"][0], original["history"][0])
        self.assertEqual(saved["history"][-1]["shots"], edit)
        self.assertEqual(saved["history"][-1]["input"], "换成她眯眼")
        self.assertEqual(saved["history"][-1]["intentional"], [base[1]["id"]])
        await self.draft("save", label="恢复旧稿", shots=base, fork=True)
        self.token = (await self.detail())["draft_token"]
        restored = await self.draft()
        self.assertEqual(restored["history"][:-1], saved["history"])
        self.assertEqual(restored["history"][-1]["shots"], base)
        self.model.assert_not_called()

    async def test_preview_selected_then_continue_without_persisting(self):
        before = await self.draft()
        first, second = before["history"][0]["shots"]
        self.model.return_value = {"shots": ["镜头停在女孩的手上。"]}
        preview = await self.draft("suggest", selected=[second["id"]], input="这镜放慢一点")
        self.assertEqual(preview["shots"], [first, dict(second, text=self.model.return_value["shots"][0])])
        self.model.assert_called_once()
        mismatch = await self.draft("suggest", selected=[second["id"]], input="修改第一镜")
        self.assertNotIn("shots", mismatch)
        self.model.assert_called_once()
        self.model.return_value = {"shots": ["海浪拍岸。", "她闭上眼。", "她闭上眼。"]}
        suggestions = await self.draft("continue", selected=[second["id"]], branch=["远处有人挥手。"])
        self.assertEqual(suggestions["choices"], ["海浪拍岸。", "她闭上眼。"])
        branch = json.loads(self.model.call_args.args[1][0]["content"])
        self.assertEqual(branch["续写位置"], 2)
        self.assertEqual(branch["候选分支"], ["远处有人挥手。"])
        self.assertEqual(before, await self.draft())

    async def test_refuse_wrong_token_other_owner_and_withdrawn_terms(self):
        await self.draft(status=409, token="stale")
        second = (await (await self.client.post("/api/projects", headers=self.headers)).json())["id"]
        body = dict(action="open", token=self.token)
        response = await self.client.post("/api/projects/" + second + "/draft", json=body, headers=self.headers)
        self.assertEqual(response.status, 409)
        other = (await (await self.client.post("/api/profiles", json={"name": "二号"})).json())["id"]
        response = await self.client.post(self.url + "/draft", json=body, cookies={"ve_profile": other},
                                          headers={**self.headers, "X-VE-Profile": other})
        self.assertEqual(response.status, 404)
        await self.draft(status=409)
        self.token = (await self.detail())["draft_token"]
        await self.consent(False)
        await self.draft(status=403)
        await self.consent(True)
        await self.draft(status=409)
        self.model.assert_not_called()

    async def test_late_suggestion_rechecked_after_model_returns(self):
        initial = await self.draft()
        base = initial["history"][0]["shots"]
        started, finished = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            started.set()
            await finished.wait()
            return {"choices": ["一条迟到的候选。"]}

        with patch("videoengine.draft_editor.asyncio.to_thread", side_effect=delayed):
            pending = asyncio.create_task(self.draft("continue", 409, selected=[base[0]["id"]]))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                await self.draft("save", shots=[base[1], base[0]])
            finally:
                finished.set()
                await pending
        self.token = (await self.detail())["draft_token"]
        updated = await self.draft()
        self.assertEqual(updated["history"][-1]["shots"], list(reversed(base)))
        self.assertEqual(len(updated["history"]), 2)

    async def test_bad_requests_are_atomic(self):
        original = await self.draft()
        a, b = original["history"][0]["shots"]
        for changed in ([], [a, a], [a] * 13, [dict(a, duration=False)], [dict(a, duration=-1)],
                        [dict(b, text="  ")], [dict(a, locks=["未知"])], [dict(a, id="new", origin=2)],
                        [dict(a, origin=2)], [dict(b, parents="invalid")], [dict(a, url="/external")]):
            with self.subTest(changed=changed):
                await self.draft("save", 400, shots=changed)
        await self.draft("suggest", 400, selected=["missing"], input="拉近")
        await self.draft("continue", 400, selected=[])
        await self.draft("continue", 400, selected=[a["id"]], branch=[None])
        await self.draft("save", 400, shots=[b, a], orientation="方形")
        await self.draft("unknown", 400)
        self.model.assert_not_called()
        self.assertEqual(original, await self.draft())

    async def test_model_failure_and_malformed_output_do_not_overwrite(self):
        before = await self.draft()
        self.model.return_value = {"shots": ["一", "二"]}
        await self.draft("suggest", 422, input="增加第3镜")
        self.model.side_effect = RuntimeError("unavailable")
        await self.draft("suggest", 422, input="再加一镜")
        self.assertEqual(before, await self.draft())

    async def test_conversation_add_third_and_delete_only_after_review(self):
        self.model.return_value = {"shots": ["女孩起身。"]}
        updated = await self.send("增加第3镜", "add-new-shot-03")
        self.assertEqual(updated["shots"], [*self.shots, "女孩起身。"])
        self.assertEqual(updated["messages"][-1]["kind"], "proposal")
        self.assertEqual(updated["status"], "awaiting")
        review = await self.send("删除第2镜", "remove-shot-02")
        self.assertEqual(review["messages"][-1]["kind"], "draft_request")
        self.assertEqual(review["shots"], updated["shots"])
        self.model.assert_called_once()

    async def test_protection_requires_original_literal_and_stable_identity(self):
        first, second = (await self.draft())["history"][0]["shots"]
        identity = first["id"]
        locked = dict(first, locks=["人物"])
        protected = {identity: {"人物": "女孩"}}
        for fields in [None, [], {}, {identity: {"服装": "女孩"}}, {identity: {"人物": " "}},
                       {"missing": {"人物": "女孩"}}, {identity: {"人物": "男孩"}}]:
            await self.draft("save", 400, shots=[locked, second], protected=fields)
        await self.draft("save", 400, shots=[dict(locked, text="男孩"), second],
                         protected={identity: {"人物": "男孩"}})
        await self.draft("save", 400, shots=[dict(locked, locks=["人物", "人物"]), second], protected=protected)
        await self.draft("save", shots=[locked, second], protected=protected)
        self.token = (await self.detail())["draft_token"]
        current = await self.draft()
        self.assertEqual(current["history"][-1]["protected"], protected)
        await self.draft("save", 400, shots=[second], fork=True)
        await self.draft("save", 400, shots=[dict(locked, text="男孩在海边。"), second], protected=protected)
        await self.draft("save", 400, shots=[dict(locked, duration=2), second],
                         protected={identity: {"人物": "女"}})
        await self.draft("save", 400, shots=[dict(first, text="男孩在海边。"), second])
        await self.draft("save", 400, shots=[first, dict(second, duration=4)])
        await self.draft("save", 400, shots=[first, second], orientation="横屏")
        await self.draft("save", 400, shots=[second, first])
        self.assertEqual(await self.draft(), current)
        # Changing the unlocked part and moving the shot keep the protected span.
        revised = dict(locked, text="女孩闭上眼睛。")
        await self.draft("save", shots=[second, revised], protected=protected)
        self.token = (await self.detail())["draft_token"]
        self.assertEqual((await self.draft())["history"][-1]["protected"], protected)
        await self.draft("save", shots=[second, dict(revised, locks=[])])
        self.token = (await self.detail())["draft_token"]
        self.assertNotIn("protected", (await self.draft())["history"][-1])
        await self.draft("save", shots=[second])
        self.model.assert_not_called()

    async def test_new_shot_lock_can_use_new_literal_but_not_foreign_source(self):
        base = (await self.draft())["history"][0]["shots"]
        new = dict(id="fresh", duration=5, locks=["时间", "服装"], text="黄昏，女孩穿白裙。", origin=None)
        protected = {"fresh": {"时间": "黄昏", "服装": "白裙"}}
        await self.draft("save", 400, shots=[*base, dict(new, origin=2)], protected=protected)
        await self.draft("save", shots=[*base, new], protected=protected)
        self.token = (await self.detail())["draft_token"]
        self.assertEqual((await self.draft())["history"][-1]["protected"], protected)

    async def test_insert_followed_by_recent_reference_does_not_edit_shifted_neighbor(self):
        first, second = (await self.draft())["history"][0]["shots"]
        inserted = dict(id="middle", text="海浪向前。", locks=[], origin=None, duration=2)
        await self.draft("save", shots=[first, inserted, second])
        detail = await self.detail()
        self.assertEqual(detail["messages"][-1]["payload"]["edited_shots"], [2])
        self.token = detail["draft_token"]
        self.model.return_value = {"shots": ["海浪缓缓向前。"]}
        proposal = await self.draft("suggest", input="刚才那个慢一点")
        self.assertEqual(proposal["shots"], [first, dict(inserted, text="海浪缓缓向前。"), second])
        await self.draft("save", shots=[second, inserted, first])
        detail = await self.detail()
        self.assertEqual(detail["messages"][-1]["payload"]["edited_shots"], [])
        self.token = detail["draft_token"]
        clarification = await self.draft("suggest", input="刚才那个慢点")
        self.assertNotIn("shots", clarification)
        self.model.assert_called_once()

    async def test_suggest_rejects_missing_or_unselected_edits_before_preview(self):
        state = await self.draft()
        blocked = dict(ready=True, reply="动作修改", shots=["越界的文字。", self.shots[1]])
        with patch("videoengine.draft_editor.suggest", return_value=blocked):
            await self.draft("suggest", 400, selected=["orig2"], input="第2镜慢一点")
            blocked["intent"] = dict(edited=[2], source=[1,2], clarify=False)
            await self.draft("suggest", 400, selected=["orig2"], input="第2镜慢一点")
            blocked["shots"] = self.shots[:]
            blocked["intent"]["edited"] = []
            await self.draft("suggest", 400, input="修改第二镜")
        self.assertEqual(await self.draft(), state)

    async def test_mixed_edit_atomic_and_only_project_orientation(self):
        original = (await self.detail())["preferences"]["defaults"]
        self.model.return_value = {"shots": ["镜头缓慢推进到人物身旁。","她抬手挡住阳光。"]}
        p = await self.send("第二镜慢一点，后面加一镜，改成横屏", "mixed-1")
        self.assertEqual(p["shots"], self.shots[:1] + self.model.return_value["shots"])
        self.assertEqual(p["preferences"]["defaults"], original)
        self.assertEqual(p["preferences"]["effective"]["aspect_ratio"], "横屏")
        self.model.return_value = {"shots": []}
        with self.assertLogs(level="ERROR"):
            failed = await self.send("第二镜慢一点，后面加一镜，改成竖屏", "mixed-2")
        self.assertEqual(failed["shots"], p["shots"])
        self.assertEqual(failed["preferences"]["effective"]["aspect_ratio"], "横屏")
        self.assertEqual(failed["status"], "awaiting")

    async def test_draft_edits_from_adopted_not_latest_candidate(self):
        self.fixture_jobs = 2
        # Only synthetic, completed fixture jobs. No media is opened.
        with self.ws.db() as db:
            for job, candidate in (("film01",False),("film02",True)):
                snap = {"mode":"rough_cut","outline":job,"shots":[job+"甲",job+"乙"]}
                plan = {"shots":[{"action":t} for t in snap["shots"]]}
                db.execute("INSERT INTO jobs VALUES(?,?,?,?,'complete',NULL,'')",
                           (job,self.pid,json.dumps(snap),json.dumps(plan)))
                note(db,self.pid,"assistant","粗剪","video",
                     dict(job=job,candidate=candidate,video={"id":job},
                          shots=[{"index":i,"job":job} for i in (1,2)]))
            db.execute("UPDATE projects SET status='completed' WHERE id=?", (self.pid,))
        self.token = (await self.detail())["draft_token"]
        state = await self.draft()
        shots = state["history"][-1]["shots"]
        self.assertEqual([s["text"] for s in shots],["film01甲","film01乙"])
        self.model.return_value = {"shots":["她起身。"]}
        p = await self.send("增加第3镜","draft-from-film")
        self.assertEqual(p["status"],"completed")
        self.assertEqual(p["messages"][-1]["kind"],"draft_request")
        pending = p["messages"][-1]["payload"]
        self.assertEqual(pending["before"],shots)
        self.token = p["draft_token"]
        await self.draft("save",shots=pending["shots"])
        current = await self.detail()
        self.assertEqual(current["shots"],["film01甲","film01乙","她起身。"])
        self.assertEqual(current["active_version_job"],"film01")
        self.assertEqual(current["outline"],"film01")
        with self.ws.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE state='complete'").fetchone()[0],2)
