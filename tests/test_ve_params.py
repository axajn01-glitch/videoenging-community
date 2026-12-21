"""No service, model execution, large files, or user workspace needed."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from videoengine import memory, ve_params as vp


def parse(notes):
    # Fixture: return the last explicit whole-film instruction.
    commands = {"本片用自动": "auto", "本片用H3": "h3", "本片用Wan": "wan"}
    return next((commands[t] for t in reversed(notes) if t in commands), "auto")


def values(**changes):
    return dict({"project": {}, "defaults": {}, "muted": [], "forget": [], "models": {}}, **changes)


class PanelSettings(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE projects(id TEXT PRIMARY KEY,owner TEXT);
            INSERT INTO projects VALUES('p','one'),('q','one'),('r','two');
            CREATE TABLE jobs(id TEXT PRIMARY KEY,project TEXT,created TEXT,state TEXT,error TEXT,snapshot TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,project TEXT,role TEXT,kind TEXT,text TEXT,payload TEXT,created TEXT);
        """)
        memory.init(self.db)
        self.p = dict(id="p", owner="one", outline="两个镜头", shots=["转身", "离开"])
        self.host = SimpleNamespace(wid="isolated", terms=SimpleNamespace(accepted=lambda owner: owner == "one"))
        self.env = patch.dict(os.environ, {"VIDEOENGINE_GPU_UUID":"GPU-fixture-123456",
                                         "VIDEOENGINE_PROFILE":"standard-cu130"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db.execute("BEGIN")

    def caps(self, found=("wan","h3","qwen")):
        with patch.object(vp, "_inventory", return_value=set(found)), patch.object(vp, "_duration", return_value=10):
            return vp.capabilities(self.host, self.db, self.p, parse)

    def apply(self, **changes):
        return vp.apply_params(self.host, self.db, self.p, values(**changes), self.caps())

    def test_preferences_are_chat_visible_with_separate_user_and_project_scopes(self):
        a = self.apply(project={"sound":"无声","aspect_ratio":"横屏"},
                       defaults={"sound":"旁白","aspect_ratio":"竖屏"}, muted=["sound"])
        self.assertEqual(a["effective"], {"sound":"无声","aspect_ratio":"横屏"})
        self.assertEqual(a["muted"], ["sound"])
        b = memory.preferences(self.db, "one", "q")
        self.assertEqual(b["effective"], {"sound":"旁白","aspect_ratio":"竖屏"})
        self.assertFalse(memory.preferences(self.db, "two", "r")["effective"])
        reply = memory.handle(self.db, "one", "p", "storyboard", "查看偏好")["reply"]
        self.assertIn("旁白", reply)
        self.assertIn("无声", reply)
        updated = self.apply(project={"sound":""}, defaults={"aspect_ratio":""})
        self.assertEqual(updated["effective"], {"sound":"旁白","aspect_ratio":"横屏"})
        self.assertNotIn("aspect_ratio", updated["defaults"])
        self.assertFalse(updated["muted"])

    def test_forget_removes_suggestion_evidence_not_project_values(self):
        self.apply(project={"sound":"环境声"})
        memory.handle(self.db, "one","q","storyboard","这次用环境声")
        memory.handle(self.db, "two","r","storyboard","这次用环境声")
        self.assertTrue(memory.suggest(self.db,"one","new","storyboard"))
        self.apply(forget=["sound"])
        self.assertFalse(memory.current(self.db, "one", "new"))
        self.assertFalse(memory.suggest(self.db,"one","another","storyboard"))
        self.assertEqual(memory.preferences(self.db,"one","q")["project"]["sound"], "环境声")
        self.assertEqual(self.db.execute("SELECT learn FROM memory_choices WHERE user_id='two'").fetchone()[0],1)

    def test_bad_choices_write_nothing(self):
        for changes in (dict(project={"sound":"环境声"},defaults={"aspect_ratio":"16:9"}),
                        dict(project={"unknown":""}), dict(muted=[["aspect_ratio"]]), dict(muted=["sound","sound"]),
                        dict(forget=["sound"],defaults={"sound":"旁白"}), dict(models={"编剧":"qwen"}),
                        dict(models={"粗剪":"unknown"}), dict(models={"单镜预览":"h3"}), dict(extra=True)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.apply(**changes)
        self.assertEqual(self.db.total_changes,3)  # only the fixture projects

    def test_caller_rolls_back_settings_on_late_failure(self):
        with self.assertRaisesRegex(RuntimeError,"interrupted"), self.db:
            self.apply(project={"sound":"旁白"},models={"粗剪":"h3"},muted=["sound"])
            raise RuntimeError("interrupted")
        self.assertFalse(memory.preferences(self.db, "one", "p")["project"])
        self.assertEqual(vp.selected_model(self.db, "p", parse, []), "auto")

    def test_model_routing_keeps_prior_text_and_respects_later_explicit_messages(self):
        self.db.execute("INSERT INTO messages(project,role,kind,text) VALUES('p','user','text','本片用H3')")
        self.assertEqual(next(m["id"] for m in self.caps()["models"] if m["selected"]), "h3")
        self.apply(models={"粗剪":"wan"})
        notes = ["本片用H3","开门"]
        self.assertEqual(vp.selected_model(self.db,"p",parse,notes),"wan")
        self.assertEqual(vp.selected_model(self.db,"p",parse,notes+["本片用自动"]),"auto")
        self.assertEqual(vp.selected_model(self.db,"q",parse,notes),"h3")
        self.assertEqual(len(notes),2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],0)
        missing = self.caps(("h3",))
        self.assertIn("未核实", missing["notice"])
        with self.assertRaises(ValueError):
            vp.apply_params(self.host,self.db,self.p,values(models={"粗剪":"wan"}),missing)
        self.apply(models={"粗剪":"auto"})
        self.assertEqual(vp.selected_model(self.db,"p",parse,notes),"auto")

    def test_missing_inventory_or_revocation_hides_models(self):
        self.assertEqual(self.caps(())["models"],[])
        with patch.object(vp,"_inventory",side_effect=OSError):
            self.assertFalse(vp.capabilities(self.host,self.db,self.p,parse)["models"])
        allowed = self.caps()
        self.host.terms.accepted = lambda owner:False
        self.assertEqual(self.caps()["models"],[])
        with self.assertRaises(ValueError):
            vp.apply_params(self.host,self.db,self.p,values(project={"sound":"无声"}),allowed)

    def test_inventory_uses_locked_paths_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [dict(path=f"group/{i}", bytes=3) for i in range(1,14)]
            manifest = root / "models.json"
            manifest.write_text(json.dumps(dict(files=rows)), encoding="utf8")
            for path in ("group/1","step3/text/runtime/llama-server.exe","group/11","group/12","group/13",
                         "step2/runtime/ComfyUI/main.py","step2/runtime/venv/Scripts/python.exe","other/unlocked"):
                x=root / path
                x.parent.mkdir(parents=True, exist_ok=True)
                x.write_bytes(b"abc")
            with patch.object(vp,"_LOCK",manifest), \
                    patch.object(vp,"_LOCK_SHA",hashlib.sha256(manifest.read_bytes()).hexdigest()), \
                    patch.dict(os.environ, {"VIDEOENGINE_CACHE_ROOT":tmp, "VIDEOENGINE_PYTHON":""}):
                self.assertEqual(vp._inventory(),{"wan","qwen"})
                with patch.dict(os.environ, {"VIDEOENGINE_PROFILE":"wrong-profile"}):
                    self.assertFalse(vp._inventory())
                with patch.dict(os.environ, {"VIDEOENGINE_GPU_UUID":""}):
                    self.assertFalse(vp._inventory())
                (root / "group/12").write_bytes(b"x")
                self.assertEqual(vp._inventory(),{"qwen"})
                manifest.write_bytes(b"bad")
                self.assertFalse(vp._inventory())

    def test_history_excludes_other_devices_unknown_jobs_edits_and_other_users(self):
        sample = {"mode":"rough_cut", "submitted_with":{"workspace_id":"isolated"}, "shots":["a","b"],
                  "video_model":"wan"}
        unknown = sample.copy()
        vp.tag_job(sample)
        self.assertNotIn(os.environ["VIDEOENGINE_GPU_UUID"],json.dumps(sample))
        with patch.dict(os.environ, {"VIDEOENGINE_GPU_UUID":""}):
            vp.tag_job(unknown)
            self.assertNotIn("ve_device_group",unknown)
        start = datetime(2026,12,15,12,0,0)
        end = start + timedelta(seconds=70)
        for j,(project,snap) in enumerate([("p",unknown),("r",sample),("q",sample),
                          ("q",dict(sample,ve_device_group="old")),("q",dict(sample,source_job="p"))]):
            self.db.execute("INSERT INTO jobs VALUES(?,?,?,'complete',NULL,?)",
                            (str(j),project,start.isoformat(),json.dumps(snap)))
            data = {"job":str(j),"cuts":[{"timeline_start":t,"timeline_end":t+5,"size":[480,640]} for t in (0,5)]}
            self.db.execute("INSERT INTO messages(project,kind,payload,created) VALUES(?,'video',?,?)",
                            (project,json.dumps(data),end.isoformat()))
        rows = self.caps()["history"]
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["elapsed"],rows[0]["seconds"],rows[0]["width"]), (70,10,480))
        self.assertIsNone(rows[0]["peak_mb"])
        self.assertNotIn("GPU-",json.dumps(self.caps()))

    def test_narration_is_only_the_adopted_complete_script(self):
        self.db.execute("ALTER TABLE jobs ADD COLUMN plan TEXT")
        for job,pid,text in (("old","p","旧稿"),("chosen","p","  "),("foreign","r","他人")):
            plan = json.dumps(dict(shots=[dict(narration=text),dict(narration="")]))
            self.db.execute("INSERT INTO jobs(id,project,state,plan,snapshot) VALUES(?,?,'complete',?,'{}')",
                            (job,pid,plan))
        with patch.object(vp,"_voice_status",return_value="missing"):
            self.p.update(status="completed", active_version_job="chosen")
            info = self.caps()["narration"]
            self.assertEqual((info["voice"],info["shots"],info["lines"]),("missing",2,0))
            self.assertIn("没有旁白词",info["message"])
            self.p.update(active_version_job="old")
            info = self.caps()["narration"]
            self.assertEqual(info["lines"],1)
            self.assertNotIn("旧稿",json.dumps(info,ensure_ascii=False))
            self.p.update(active_version_job="foreign")
            self.assertIsNone(self.caps()["narration"]["lines"])
            self.p.update(status="awaiting",active_version_job="old")
            self.assertIsNone(self.caps()["narration"]["lines"])
            self.host.terms.accepted = lambda owner: False
            self.assertNotIn("narration",self.caps())

    def test_voice_selection_uses_desktop_api_without_audio_or_shell_input(self):
        self.assertIn("SelectVoiceByHints", vp._SELECT_VOICE)
        self.assertNotIn(".Speak(",vp._SELECT_VOICE)
        self.assertNotIn("SetOutputToWaveFile",vp._SELECT_VOICE)
        if os.name == "nt":
            with patch.object(vp.subprocess,"run") as run:
                for b, expected in [(b"available","available"),(b"missing","missing"),(b"error","unknown")]:
                    run.return_value=SimpleNamespace(returncode=0,stdout=b)
                    self.assertEqual(vp._probe_voice(),expected)
                run.side_effect=PermissionError
                self.assertEqual(vp._probe_voice(),"unknown")

    def test_history_measured_peak_scope_and_frame_count(self):
        sample = {"mode":"rough_cut","submitted_with":{"workspace_id":"isolated"},"shots":["a","b"],
                  "video_model":"h3","selected_frames":{"1":{}}}
        vp.tag_job(sample)
        self.p.update(first_frames=[dict(selected=True,shot=1)])
        monitor = vp._Meter()
        with patch.object(vp,"_sample",side_effect=[(6700,8000,1250),(2000,8000,5950),None]), \
                patch.object(monitor.stop,"wait",return_value=False):
            monitor.observe("test")
        payload = {"cuts":[{"shot":i+1,"timeline_start":t,"timeline_end":t+5,"size":[640,480]}
                           for i,t in enumerate([0,5])]}
        monitor.finish(payload,False)
        self.assertEqual(vp._peaks(json.dumps(payload["ve_gpu"])),(5950,4700))
        self.assertEqual(vp._peaks(json.dumps(dict(payload["ve_gpu"],scope="unknown"))),(None,None))
        self.assertEqual(vp._peaks(json.dumps(dict(payload["ve_gpu"],first_mib=9000))),(None,None))
        for j,(body,data) in enumerate([
                (sample,payload),(sample,dict(payload,ve_resumed=True)),(dict(sample,video_model="auto"),payload),
                (dict(sample,selected_frames={}),payload),(dict(sample,selected_frames={"2":{}}),payload),
                (sample,dict(payload,cuts=[payload["cuts"][0]]*2))]):
            self.db.execute("INSERT INTO jobs VALUES(?,?,?,'complete',NULL,?)",
                            (str(j),"q","2026-12-15T10:00:00",json.dumps(body)))
            self.db.execute("INSERT INTO messages(project,kind,payload,created) VALUES(?,'video',?,?)",
                            ("q",json.dumps(dict(data,job=str(j))),"2026-12-15T10:05:00"))
        rows=self.caps()["history"]
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["peak_mb"],rows[0]["rise_mb"],rows[0]["elapsed"]),(5950,4700,300))
        resumed={}
        monitor.finish(resumed,True)
        self.assertEqual(resumed,{"ve_resumed":True})

    def test_sample_limits_unavailable_or_revoked(self):
        self.assertIsNone(vp._sample_device())
        with patch.object(vp,"_nvml_memory",side_effect=PermissionError):
            self.assertIsNone(vp._sample("gpu"))
        token=vp._SPACE.set((30,8192,8000))
        try:
            info=self.caps()
            self.assertEqual((info["available_mb"],info["total_mb"]),(30,8192))
            self.host.terms.accepted = lambda owner: False
            self.assertNotIn("available_mb",self.caps())
        finally:
            vp._SPACE.reset(token)
        self.assertIsNone(vp._SPACE.get())


if __name__ == "__main__":
    unittest.main()
