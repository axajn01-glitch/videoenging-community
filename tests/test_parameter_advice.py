"""Parameter advice through the application's file-only router. No actual inference."""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from videoengine import planner, ve_assist, ve_params
from videoengine.app import Workspace
from test_workspace import _FileClient


class ParameterAdvice(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name) / "isolated")
        self.client = _FileClient(self.ws.application())
        self.headers = {"Origin": self.client.origin, "X-VE-Profile": "default"}
        self.models = self.enterContext(patch.object(ve_params, "_inventory", return_value={"wan", "h3", "qwen"}))
        self.answer = self.enterContext(patch.object(planner, "_complete", return_value={
            "aspect_ratio": "竖屏", "sound": "无声", "model": "保留"}))
        await self.consent(True)
        response = await self.client.post("/api/projects", headers=self.headers)
        self.url = "/api/projects/" + (await response.json())["id"] + "/assist"
        self.before = await self.send({"action": "read"})
        self.draft = {"text": "做竖屏无声短片。", "aspect_ratio": "横屏", "sound": "环境声",
                      "model": "auto", "reference": "横屏"}

    async def consent(self, accept):
        data = dict(profile="default", version=self.ws.terms.version, accept=accept, rights=True, territory="allowed")
        response = await self.client.post("/api/terms", json=data, headers=self.headers)
        self.assertEqual(response.status, 200)

    async def send(self, data, status=200, headers=None):
        response = await self.client.post(self.url, json=data, headers=self.headers if headers is None else headers)
        self.assertEqual(response.status, status, await response.read())
        if status == 200:
            self.assertIn("no-store", response.headers["Cache-Control"])
            return await response.json()

    async def advise(self, status=200, **draft):
        return await self.send(dict(action="advise", token=self.before["token"],
                                    payload={**self.draft, **draft}), status)

    async def test_review_only_bounded_and_reference_conflict(self):
        result = await self.advise()
        self.assertEqual(set(result), {"token", "basis", "job", "advice", "notice"})
        self.assertEqual(result["token"], self.before["token"])
        self.assertEqual(result["basis"], self.before["basis"])
        self.assertEqual(result["job"], self.before["job"])
        self.assertIn("裁切", result["notice"])
        self.assertEqual({x["key"]:x["value"] for x in result["advice"]},
                         {"aspect_ratio": "竖屏", "sound": "无声"})
        self.assertTrue(all(x["reason"] for x in result["advice"]))
        self.assertEqual(self.answer.call_count, 1)
        args, kwargs = self.answer.call_args
        self.assertEqual(kwargs["budget"], 30)
        self.assertEqual(len(args[1]), 1)
        self.assertNotIn(self.before["token"], args[1][0]["content"])
        self.assertFalse(args[2]["additionalProperties"])
        self.assertNotIn("横屏", args[2]["properties"]["aspect_ratio"]["enum"])
        after = await self.send({"action": "read"})
        for field in ("token", "data", "prefs", "memory", "job", "preset"):
            self.assertEqual(after[field], self.before[field])
        with self.ws.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    async def test_explicit_size_negation_and_locked_model(self):
        self.answer.return_value = dict(aspect_ratio="保留", sound="保留", model="保留")
        response = await self.advise(text="做 9:16 短片，不要旁白。本片用Wan。", model="h3")
        self.assertEqual(response["advice"], [])
        self.assertIn("已选模型", response["notice"])
        self.assertIn("像素", response["notice"])
        properties = self.answer.call_args.args[2]["properties"]
        self.assertEqual(properties["model"]["enum"], ["保留"])
        self.assertEqual(properties["aspect_ratio"]["enum"], ["保留"])
        self.assertNotIn("旁白", properties["sound"]["enum"])
        self.answer.return_value["model"] = "wan"
        await self.advise(503, text="本片用Wan", model="h3")
        await self.advise(503, text="本片不要用Wan")
        result = await self.advise(text="本片用Wan")
        self.assertEqual(result["advice"][0]["value"], "wan")

    async def test_malformed_or_unsupported_drafts_never_start(self):
        for invalid in ({"model": "qwen"}, {"text": " "}, {"text": "字"*801}, {"reference": "other"},
                        {"sound": []}, {"aspect_ratio": "16:9"}, {"extra": 1}):
            await self.advise(400, **invalid)
        data = dict(action="advise", token=self.before["token"], payload=self.draft)
        await self.send(data, 403, {})
        await self.send(data, 409, {**self.headers, "X-VE-Profile": "other"})
        await self.send({**data, "job": "A"}, 400)
        await self.send({**data, "token": "old"}, 409)
        await self.consent(False)
        await self.send(data, 403)
        self.answer.assert_not_called()

    async def test_unavailable_or_busy_model_never_starts(self):
        async with self.ws.gpu:
            await self.advise(409)
        async with self.ws._text_model:
            await self.advise(409)
        self.models.return_value = {"wan"}
        await self.advise(409)
        self.before = await self.send({"action":"read"})
        await self.advise(503)
        self.answer.assert_not_called()

    async def test_no_freeform_unsupported_or_partial_output(self):
        for value in (None, {}, {"aspect_ratio": "竖屏"}, {**self.answer.return_value, "extra":"ok"},
                      {**self.answer.return_value, "sound": "旁白"},
                      {**self.answer.return_value, "aspect_ratio": "9:16"}):
            self.answer.return_value = value
            await self.advise(503)
        self.answer.side_effect = TimeoutError()
        await self.advise(504)
        self.assertEqual((await self.send({"action":"read"}))["token"], self.before["token"])

    async def test_identity_and_available_models_rechecked_after_return(self):
        def change_profile(*args, **kwargs):
            self.ws._director_epoch = "profile changed"
            return self.answer.return_value
        self.answer.side_effect = change_profile
        await self.advise(409)
        self.before = await self.send({"action":"read"})
        def remove_route(*args, **kwargs):
            self.models.return_value = {"qwen", "h3"}
            return self.answer.return_value
        self.answer.side_effect = remove_route
        await self.advise(409)

    async def test_timeout_keeps_resource_lock_until_worker_finishes(self):
        release = threading.Event()
        def pending(*args, **kwargs):
            release.wait(3)
            return self.answer.return_value
        self.answer.side_effect = pending
        try:
            with patch.object(ve_assist, "ADVICE_TIMEOUT", 0.15):
                await self.advise(504)
            self.assertTrue(self.ws._text_model.locked())
            await self.advise(409)
            self.assertEqual(self.answer.call_count, 1)
        finally:
            release.set()
            await asyncio.gather(*tuple(self.ws.tasks))
        self.assertFalse(self.ws._text_model.locked())

    async def test_volatile_diagnostics_do_not_invalidate_current_form(self):
        current = ve_params.capabilities
        def vary(*args):
            result = current(*args)
            result.update(available_mb=33, total_mb=1088, narration=dict(message="检测中"))
            return result
        with patch.object(ve_params, "capabilities", side_effect=vary):
            await self.advise()


if __name__ == "__main__":
    unittest.main()
