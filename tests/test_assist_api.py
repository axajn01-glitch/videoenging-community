"""Integration tests for the versioned assist handler and the local settings module.

Use real in-memory SQLite transactions and aiohttp responses. Requests, accepted
users, origin, availability and the model parser are test doubles. No IO to a
user project, network, cache, model or media.
"""
from contextlib import contextmanager
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import web
from videoengine import ve_assist as api


HOST = "127.0.0.1:8271"
ORIGIN = "http://" + HOST
BUSY = {"discussing", "queued", "planning", "rendering"}


def model_parser(notes):
    return {"本片用H3": "h3", "本片用Wan": "wan"}.get(notes[-1], "auto") if notes else "auto"


def check(value):
    if "禁止样例" in value:
        raise ValueError("不允许写入此测试文本")


def film(job):
    shots = [{"index": i, "job": job} for i in (1, 2, 3, 4)]
    cuts = [dict(shot=i, timeline_start=(i-1)*5, timeline_end=i*5) for i in (1, 2, 3, 4)]
    return dict(job=job, shots=shots, cuts=cuts, video={"id": "asset-"+job})


def project(pid, owner):
    return dict(id=pid, owner=owner, status="completed", active_version_job="v2", updated=20,
                continuity={"token": "cut-v2"}, shots=["等待", "走近", "拿起", "放回"],
                versions=[{"job": "v1", "active": False}, {"job": "v2", "active": True}],
                messages=[dict(kind="video", id=i, payload=film("v"+str(i))) for i in (1, 2)])


def body():
    # Matches the payload keys of vePlan, veBeats, veRevision and veStory.
    return dict(intent="左手拿红杯，结尾放回桌面",
                plan={"3": dict(brief="伸手", text="近景，固定机位", choices={"景别":"近景", "运镜":"固定机位"})},
                beats={"3": dict(duration=5, rows=[dict(end=2.5, text="握住杯柄"),
                                                  dict(end=5, text="放回桌面")])},
                notes=[dict(shot=3, job="v2", time=12.875, offset=2.875, text="碰到杯柄前停一下")],
                problem={"3": dict(note="抬手太急", kind="节奏", source="成片", at=12.875)},
                story={"3": dict(start=dict(person="女孩", outfit="白衬衫", prop="红杯", action="伸手"),
                                 end=dict(prop="红杯在桌上"), confirmed=True)})


class Workspace:
    def __init__(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE profiles(id TEXT PRIMARY KEY);
            INSERT INTO profiles VALUES('a'),('b');
            CREATE TABLE projects(id TEXT PRIMARY KEY,owner TEXT REFERENCES profiles(id));
            INSERT INTO projects VALUES('p','a'),('q','a'),('r','b');
            CREATE TABLE messages(id INTEGER PRIMARY KEY,project TEXT,role TEXT,kind TEXT,text TEXT);
        """)
        api.memory.init(self.con)
        self.con.commit()
        self.projects = {pid:project(pid,owner) for pid,owner in self.con.execute("SELECT * FROM projects")}
        self.wid = "isolated-workspace"
        self._director_epoch = "one"
        self.accepted = {"a","b"}
        self.terms = SimpleNamespace(version="terms-v1", accepted=self.accepted.__contains__)

    @contextmanager
    def db(self):
        self.con.execute("BEGIN")
        with self.con:
            yield self.con

    def project(self, req, db):
        pid, actor = req.match_info["pid"], req.cookies["ve_profile"]
        if actor != req.headers["X-VE-Profile"]:
            raise web.HTTPConflict()
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND owner=?", (pid,actor)).fetchone():
            raise web.HTTPNotFound()
        if not self.terms.accepted(actor):
            raise web.HTTPForbidden()
        return self.projects[pid]

    def project_detail(self, db, p):
        return deepcopy(p)


class AssistApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = Workspace()
        self.db = self.ws.con
        self.addCleanup(self.db.close)
        self.models = {"h3", "qwen"}
        for name,fn in [("_inventory", lambda:self.models),("_device_key",lambda wid:None)]:
            patcher = patch.object(api.ve_params, name, fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def post(self, action="read", payload=None, token=None, *, pid="p", actor="a",
                   cookie=None, origin=ORIGIN, query="", media="application/json", raw=None, status=200):
        data = {"action":action}
        if action!="read":
            data.update(token=token,payload=payload)
        if raw is None:
            raw = json.dumps(data, ensure_ascii=False).encode()

        async def read():
            return raw

        req = SimpleNamespace(host=HOST, match_info={"pid":pid}, query_string=query, content_length=len(raw),
                              content_type=media, headers={"Origin":origin, "X-VE-Profile":actor},
                              cookies={"ve_profile":actor if cookie is None else cookie},read=read)
        try:
            response = await api.handle(self.ws,req,check,BUSY,model_parser)
        except web.HTTPException as error:
            response = error
        self.assertEqual(response.status, status, response.text[:250])
        self.assertFalse(self.db.in_transaction)
        if status==200:
            self.assertIn("no-store", response.headers["Cache-Control"])
            return json.loads(response.body)

    async def test_record_roundtrip_duplicate_save_and_isolation(self):
        p = deepcopy(self.ws.projects)
        count = self.db.total_changes
        first = await self.post()
        self.assertEqual((first["scope"],first["job"],first["data"]),(["film","v2"],"v2",{}))
        self.assertEqual(count,self.db.total_changes)
        saved = await self.post("save",body(),first["token"])
        self.assertNotEqual(saved["token"],first["token"])
        self.assertEqual(saved["data"],body())
        await self.post("save",{},first["token"],status=409)
        await self.post("save",body(),saved["token"],pid="q",status=409)
        self.assertEqual((await self.post(pid="q"))["data"],{})
        self.assertEqual((await self.post(pid="r",actor="b"))["data"],{})
        self.assertEqual((await self.post())["data"],body())
        self.assertEqual(p,self.ws.projects)
        self.assertEqual(self.db.execute("SELECT count(*) FROM messages").fetchone()[0],0)
        self.assertEqual((await self.post("save",{},saved["token"]))["data"],{})

    async def test_wrong_actor_terms_changes_revocation_and_busy(self):
        token = (await self.post())["token"]
        await self.post(actor="b",status=404)
        await self.post("save",body(),token,cookie="b",status=409)
        self.ws.accepted.remove("a")
        await self.post(status=403)
        await self.post("save",body(),token,status=403)
        self.ws.accepted.add("a")
        self.ws.terms.version="terms-v2"
        await self.post("save",body(),token,status=409)
        token = (await self.post())["token"]
        self.ws.projects["p"]["continuity"]["token"]="new-cut"
        await self.post("save",body(),token,status=409)
        self.ws.projects["p"].update(status="rendering",production={"job":"new","total":4})
        busy = await self.post()
        self.assertEqual(busy["scope"],["job","new"])
        await self.post("memory",dict(mode="pause",paused=True),busy["token"],status=409)
        self.assertFalse(api.exists(self.db,"ve_direction"))
        self.assertFalse(api.exists(self.db,"ve_taste"))

    async def test_restore_film_proposal_draft_and_missing_media(self):
        saved = await self.post("save",body(),(await self.post())["token"])
        p = self.ws.projects["p"]
        def switch(job):
            p.update(active_version_job=job,updated=p["updated"]+1)
            for v in p["versions"]:
                v["active"] = v["job"]==job
        switch("v1")
        old = await self.post()
        self.assertEqual(old["data"],{})
        await self.post("save",{},saved["token"],status=409)
        await self.post("save",body(),old["token"],status=400)
        await self.post("save",{"intent":"第一版保留"},old["token"])
        switch("v2")
        self.assertEqual((await self.post())["data"],body())
        await self.post("save",{},saved["token"],status=409)
        p["messages"][1]["payload"]["video"]["id"]="changed"
        self.assertEqual((await self.post())["data"],{})
        p["messages"].pop()
        await self.post(status=400)
        p.update(status="awaiting",messages=[dict(id=4,kind="proposal",payload={})])
        proposal=await self.post()
        self.assertEqual(proposal["scope"],["proposal",4])
        await self.post("save",body(),proposal["token"],status=400)
        await self.post("save",{"plan":{"2":{"text":"手部特写"}}},proposal["token"])
        p["shots"][1]="下一个草案"
        self.assertEqual((await self.post())["data"],{})
        p.update(status="draft",messages=[],active_version_job=None,shots=[])
        draft = await self.post()
        await self.post("save",{"story":{"1":{"confirmed":True}}},draft["token"],status=400)
        await self.post("save",{"plan":{"project":{"brief":"春天"}}},draft["token"])

    async def test_frequency_requires_consent_pause_and_forget(self):
        first = {"plan":{"1":{"choices":{"景别":"近景"}}}}
        a = await self.post("save",first,(await self.post())["token"])
        a = await self.post("save",first,a["token"])
        self.assertEqual(a["memory"]["hints"],[])
        second={"plan":{"2":{"choices":{"景别":"近景"}}}}
        q = await self.post("save",second,(await self.post(pid="q"))["token"],pid="q")
        self.assertEqual(q["memory"]["hints"],[dict(key="景别",value="近景",count=2)])
        self.assertEqual(q["memory"]["values"],{})
        self.assertEqual((await self.post(pid="r",actor="b"))["memory"]["hints"],[])
        a = await self.post()
        a = await self.post("memory",dict(mode="remember",key="景别",value="特写"),a["token"])
        self.assertEqual(a["memory"]["values"],{"景别":"特写"})
        self.assertEqual(a["memory"]["hints"],[])
        await self.post("save",{},q["token"],pid="q",status=409)
        self.assertEqual((await self.post(pid="q"))["memory"]["values"],{"景别":"特写"})
        self.assertEqual((await self.post(pid="r",actor="b"))["memory"]["values"],{})
        a = await self.post("memory",dict(mode="forget",key="景别"),a["token"])
        self.assertEqual(a["memory"],dict(paused=False,values={},hints=[]))
        self.assertEqual(a["data"],first)
        a = await self.post("memory",dict(mode="pause",paused=True),a["token"])
        await self.post("save",{"plan":{"1":{"choices":{"节奏":"慢"}},"2":{"choices":{"节奏":"慢"}}}},a["token"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM ve_votes").fetchone()[0],0)
        a = await self.post("memory",dict(mode="pause",paused=False),(await self.post())["token"])
        self.assertEqual(a["memory"]["hints"],[])

    async def test_settings_model_recheck_and_token(self):
        token = (await self.post())["token"]
        settings = dict(project={},defaults={},muted=[],forget=[],models={"粗剪":"h3"})
        self.models.remove("h3")
        await self.post("settings",settings,token,status=409)
        self.models.add("h3")
        await self.post("settings",dict(settings,models={"编剧":"qwen"}),token,status=400)
        self.assertFalse(api.exists(self.db,"ve_film_model"))
        settings.update(project={"aspect_ratio":"竖屏"},defaults={"sound":"环境声"})
        saved = await self.post("settings",settings,token)
        self.assertNotEqual(token,saved["token"])
        self.assertEqual(saved["prefs"]["project"],settings["project"])
        self.assertEqual(saved["prefs"]["defaults"],settings["defaults"])
        self.assertTrue(any(m["id"]=="h3" and m["selected"] for m in saved["caps"]["models"]))
        self.assertFalse(any(m["id"]=="h3" and m["selected"] for m in (await self.post(pid="q"))["caps"]["models"]))
        await self.post("save",{},token,status=409)

    async def test_preset_belongs_to_profile_not_project_and_never_replaces_missing_model(self):
        a, q = await self.post(), await self.post(pid="q")
        self.assertIsNone(a["preset"])
        preset = dict(aspect_ratio="横屏",sound="无声",model="h3")
        for bad in (dict(preset,model="wan"),dict(preset,sound="无"),dict(preset,aspect_ratio="16:9"),
                    dict(preset,path="x"),{}):
            await self.post("preset",bad,a["token"],status=400)
        saved = await self.post("preset",preset,a["token"])
        self.assertEqual(saved["preset"],preset)
        self.assertEqual(saved["prefs"],a["prefs"])
        self.assertEqual(saved["caps"],a["caps"])
        self.assertEqual((await self.post(pid="q"))["preset"],preset)
        self.assertIsNone((await self.post(pid="r",actor="b"))["preset"])
        await self.post("preset",None,q["token"],pid="q",status=409)
        self.models.remove("h3")
        missing = await self.post(pid="q")
        self.assertEqual(missing["preset"],preset)
        await self.post("preset",preset,missing["token"],pid="q",status=400)
        self.assertIsNone((await self.post("preset",None,missing["token"],pid="q"))["preset"])
        self.models.add("h3")
        self.assertIsNone((await self.post())["preset"])
        await self.post("preset",preset,a["token"],status=409)

    async def test_rollback_on_locked_postwrite_refresh(self):
        token=(await self.post())["token"]
        state = api.state
        def fail_after_write(*args):
            if api.exists(self.db,"ve_direction"):
                raise sqlite3.OperationalError("database is locked")
            return state(*args)
        with patch.object(api,"state",fail_after_write):
            await self.post("save",body(),token,status=409)
        self.assertFalse(api.exists(self.db,"ve_direction"))
        self.assertFalse(api.exists(self.db,"ve_votes"))
        self.assertEqual((await self.post())["token"],token)

    async def test_malformed_requests_and_unapproved_fields(self):
        await self.post(origin="https://external.invalid",status=403)
        await self.post(actor="",status=403)
        await self.post(query="pid=q",status=400)
        await self.post(media="text/plain",status=400)
        for raw in (b"{",b"null",b'{"action":"read","extra":1}',b"x"*(160*1024+1)):
            await self.post(raw=raw,status=400)
        token=(await self.post())["token"]
        for change in (dict(mode="pause",paused=1),dict(mode="forget",key="模型"),
                       dict(mode="remember",key="风格",value="禁止样例"),
                       dict(mode="remember",key="节奏",value=" ")):
            await self.post("memory",change,token,status=400)
        for data in ({"story":{"0":{}}},{"intent":"a"*501},{"intent":"禁止样例"},{"intent":"x\x00"},
                     {"intent":{"text":"example"}},{"plan":{"1":{"choices":{"私密":"a"}}}},
                     {"plan":{"1":{"choices":{"景别":" "}}}},
                     {"beats":{"3":{"duration":5,"rows":[{"end":5,"text":" "}]}}},
                     {"story":{"1":{"confirmed":1}}},{"story":{"2":{"start":{"person":"禁止样例"}}}},
                     {"filename":"not-accepted"},{"notes":[body()["notes"][0]]*257}):
            await self.post("save",data,token,status=400)
        self.assertEqual((await self.post())["data"],{})

    async def test_same_frame_notes_use_independent_ids(self):
        record = body()["notes"][0]
        token = (await self.post())["token"]
        a,b = [dict(record,id=k*32) for k in ("a","b")]
        for notes in ([a,a],[dict(a,id=None)],[dict(a,id="1")]):
            await self.post("save",{"notes":notes},token,status=400)
        saved = await self.post("save",{"notes":[a,b,record]},token)
        kept = await self.post("save",{"notes":[b,record]},saved["token"])
        self.assertEqual(kept["data"]["notes"],[b,record])
        await self.post("save",{"notes":[]},saved["token"],status=409)

    async def test_cut_boundaries_and_beat_validation(self):
        token = (await self.post())["token"]
        note = body()["notes"][0]
        for delta in ({"shot":True},{"shot":4},{"time":15,"offset":5},{"time":9.99},{"job":"v1"},
                      {"time":float("nan")},{"time":float("inf")},{"offset":True},{"offset":2.1},
                      {"text":" "},{"text":"x"*421},{"text":"禁止样例"},{"asset":"no"}):
            await self.post("save",{"notes":[dict(note,**delta)]},token,status=400)
        for ends,duration in [([],5),([1,1,5],5),([0,5],5),([3,2,5],5),([2,4],5),
                              ([2,5],4),([1,3],3),([True,5],5),([1,5],float("nan"))]:
            beats={"3":dict(duration=duration,rows=[dict(end=v,text="停顿") for v in ends])}
            await self.post("save",dict(beats=beats),token,status=400)
        await self.post("save",{"problem":{"3":{"at":15}}},token,status=400)
        valid={"notes":[dict(note,time=10,offset=0),dict(note,time=14.999,offset=4.999)]}
        saved=await self.post("save",valid,token)
        self.assertEqual(saved["data"],valid)
        active=self.ws.projects["p"]["messages"][1]["payload"]
        duplicates=[active["cuts"][2]]*2
        for cuts in ([None],None,[],duplicates):
            active["cuts"]=cuts
            current=await self.post()
            await self.post("save",valid,current["token"],status=400)
            # An incomplete old cut must not prevent unrelated storyboard work.
            await self.post("save",{"story":body()["story"]},current["token"])


if __name__ == "__main__":
    unittest.main()
