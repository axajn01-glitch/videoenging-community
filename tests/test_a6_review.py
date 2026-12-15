"""Tiny opaque byte fixtures for A6 evidence checks. No media production or service."""
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark.step8r.a6_review import baseline, review


def stamp(second):
    return f"2026-01-01T00:00:{second:02d}+00:00"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "workspace"
        self.project = uuid4().hex
        self.assets = self.home / "projects" / self.project
        self.assets.mkdir(parents=True)
        self.downloaded = Path(temp.name) / "download.mp4"
        self.database = self.home / "workspace.sqlite3"
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE projects (id TEXT PRIMARY KEY);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, project, created, role, kind, payload, text);
            CREATE TABLE assets (id TEXT PRIMARY KEY, project, kind, path, sha256);
            CREATE TABLE jobs (id TEXT PRIMARY KEY, project, created, snapshot, state);
        """)
        self.assertEqual(baseline(self.home), [])
        self.db.execute("INSERT INTO projects VALUES(?)", (self.project,))
        self.message(1, "text")
        self.version(3, "preview", {})
        self.a = self.shot(1, record_runtime=True)
        self.b = self.shot(2)
        self.first = self.version(5, "rough_cut", self.cut([self.a, self.b]))
        self.message(6, "control")
        self.retake = self.version(8, "rough_cut", self.cut([self.a, self.shot(2)]),
                                   source_job=self.first["job"], targeted_retake=True, pickup_indices=[2])
        self.message(10, "control")
        self.export(self.retake)

    def message(self, t, kind, data=None):
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                        (t, self.project, stamp(t), "assistant" if data else "user", kind,
                         json.dumps(data or {}), "PRIVATE"))

    def asset(self, kind, data=None):
        key = uuid4().hex
        content = json.dumps(data).encode() if data else key.encode()
        (self.assets / key).write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        self.db.execute("INSERT INTO assets VALUES(?,?,?,?,?)", (key, self.project, kind, key, digest))
        return {"id": key, "sha256": digest}

    def shot(self, index, record_runtime=False):
        source = self.asset("video")
        job = uuid4().hex
        (self.assets / job).write_text(json.dumps({"prompt_id": str(uuid4()), "state": "complete"}))
        data = {
            "video_backend": "h3", "video_input": {"sha256": "c" * 64},
            "video": {"sha256": source["sha256"], "job": job},
        }
        if record_runtime:
            data["runtime"] = {"backend": "MiniMax-H3-FL2VA-W4A8", "comfyui": "0.46.0",
                               "pytorch": "2.10.0+cu130", "argv": ["--offline", "--base-directory", "PRIVATE"]}
            data["video"].update(workflow="video-workflow.json", model="MiniMax H3",
                                 stream={"width": 480, "height": 640, "avg_frame_rate": "16/1"})
            graph = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "PRIVATE/h3.safetensors"}},
                     "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "PRIVATE"}}}
            (self.assets / "video-workflow.json").write_text(json.dumps(graph))
        receipt = self.asset("receipt", data)
        return {"index": index, "video": source, "receipt": receipt}

    def cut(self, shots):
        refs = {kind: self.asset(kind) for kind in ("video", "cover", "title_file")}
        edits = [{"shot": s["index"], "source_sha256": s["video"]["sha256"],
                  "sound": {"narration": "PRIVATE"}} for s in shots]
        receipt = self.asset("receipt", {"shots": edits, "exports": {
            "video": refs["video"], "cover": refs["cover"], "title": refs["title_file"]}})
        return dict(refs, shots=shots, receipt=receipt)

    def version(self, t, mode, payload, **options):
        key = uuid4().hex
        self.db.execute("INSERT INTO jobs VALUES(?,?,?,?,?)",
                        (key, self.project, stamp(t - 1), json.dumps(dict(mode=mode, **options)), "complete"))
        data = dict(payload, job=key)
        self.message(t, "video", data)
        return data

    def export(self, version):
        self.db.execute("DELETE FROM messages WHERE kind='export'")
        self.message(11, "export", version)
        self.downloaded.write_bytes((self.assets / version["video"]["id"]).read_bytes())
        self.db.commit()

    def check(self, prior=None, start=0):
        return review(self.home, prior or [], self.downloaded, stamp(start))

    def test_review_is_read_only_private_and_matches_display_numbers(self):
        before = self.database.read_bytes()
        result = self.check()
        self.assertEqual(before, self.database.read_bytes())
        self.assertEqual(result["first"]["number"], 2)
        self.assertEqual(result["retake"]["changed"], [2])
        self.assertEqual(result["export"]["number"], 3)
        self.assertEqual(result["downloaded"], result["export"]["files"]["rough-cut.mp4"])
        self.assertEqual(result["backends"], ["h3"])
        self.assertEqual(result["first_user_at"], stamp(1))
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("operator_report", result)
        self.export(self.first)
        self.assertEqual(self.check()["export"]["job"], self.first["job"])

    def test_reject_inherited_and_preexisting_results(self):
        self.assertEqual(baseline(self.home), [self.project])
        with self.assertRaises(ValueError):
            self.check(prior=baseline(self.home))
        with self.assertRaises(ValueError):
            self.check(start=2)
        with self.assertRaises(ValueError):
            baseline(self.assets)
        self.assertFalse((self.assets / "workspace.sqlite3").exists())

    def test_runtime_summary_allowlist_missing_values_and_optional_graph(self):
        a, b = self.check()["first"]["shots"]
        self.assertEqual(a["runtime"]["flags"], ["--offline"])
        self.assertEqual(a["runtime"]["pytorch"], "2.10.0+cu130")
        self.assertEqual(a["video"]["stream"], {"width": 480, "height": 640, "avg_frame_rate": "16/1"})
        self.assertEqual(a["video"]["weights"], ["h3.safetensors"])
        self.assertIsNone(b["runtime"]["backend"])
        self.assertIsNone(b["video"]["stream"])
        (self.assets / "video-workflow.json").write_text("unavailable")
        self.assertIsNone(self.check()["first"]["shots"][0]["video"]["weights"])

    def test_reject_unrelated_third_cut(self):
        unrelated = self.version(9, "rough_cut", self.cut([self.a, self.b]))
        self.export(unrelated)
        with self.assertRaisesRegex(ValueError, "首剪"):
            self.check()

    def test_reject_nontarget_replacement_and_missing_control(self):
        self.db.execute("UPDATE jobs SET snapshot=json_set(snapshot,'$.pickup_indices[0]',1) WHERE id=?",
                        (self.retake["job"],))
        self.db.commit()
        with self.assertRaises(ValueError):
            self.check()
        self.db.execute("DELETE FROM messages WHERE id=10")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "操作"):
            self.check()

    def test_reject_mismatched_download_cover_and_title(self):
        self.downloaded.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.check()
        self.export(dict(self.retake, cover=self.first["cover"]))
        with self.assertRaises(ValueError):
            self.check()
        self.export(self.retake)
        (self.assets / self.retake["title_file"]["id"]).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.check()

    def test_reject_original_file_disguised_as_download(self):
        self.downloaded = self.assets / self.retake["video"]["id"]
        with self.assertRaises(ValueError):
            self.check()

    def test_live_wal_reads_committed_data(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("INSERT INTO projects VALUES(?)", ("0" * 32,))
        self.db.commit()
        self.assertIn("0" * 32, baseline(self.home))
        self.assertTrue(self.check()["technical_checks_passed"])

    def test_wan_segmented_shot_with_new_or_reused_first_beat(self):
        for reuse in (False, True):
            with self.subTest(reuse=reuse):
                shot = self.retake["shots"][1]
                data = json.loads((self.assets / shot["receipt"]["id"]).read_bytes())
                ids, submitted, parts = [], [], {}
                for stage in ("motion-01", "motion-02"):
                    file = stage + ".mp4"
                    video = self.assets / file
                    video.write_bytes(stage.encode())
                    reused = stage == "motion-01" and reuse
                    name = "reused-motion-01.json" if reused else stage + "-job.json"
                    ids.append(str(uuid4()))
                    (self.assets / name).write_text(json.dumps({"state": "complete", "prompt_id": ids[-1]}))
                    part = parts[stage] = dict(file=file, job=name, sha256=hashlib.sha256(video.read_bytes()).hexdigest())
                    if reused:
                        part["reused_prompt_id"] = ids[0]
                    else:
                        submitted.append(name)
                data["video"] = dict(sha256=shot["video"]["sha256"], jobs=submitted)
                data.update(video_backend="wan", motion_parts=parts)
                shot["receipt"] = self.asset("receipt", data)
                self.db.execute("UPDATE messages SET payload=? WHERE id=8", (json.dumps(self.retake),))
                self.export(self.retake)
                self.assertEqual(self.check()["retake"]["shots"][1]["job"], ids)
                (self.assets / "motion-01.mp4").write_bytes(b"wrong")
                with self.assertRaisesRegex(ValueError, "分段"):
                    self.check()
