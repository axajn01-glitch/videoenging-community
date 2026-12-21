"""Check real local encodes and the edit decisions written with the export."""

from array import array
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from videoengine.editing import _bed, _interval, _timed_cues, assemble, assemble_revision


class ActionCues(unittest.TestCase):
    def test_ambience_distinguishes_rain_from_train(self):
        plan = {"segments": [{"text": "As the train departs, daylight fills the carriage."}]}
        self.assertEqual(_bed({"setting": "车厢"}, plan), "public_interior")
        self.assertEqual(_bed({"visual_prompt": "A TRAIN crossing open terrain"}, {}), "room_tone")
        self.assertEqual(_bed({"visual_prompt": "Close-up of a raincoat"}, {}), "room_tone")
        for text in ("雨滴打在玻璃上", "Heavy rainfall", "窗外Rain", "It is raining near the train"):
            with self.subTest(text=text):
                self.assertEqual(_bed({"confirmed_shot": text}, plan), "rain")

    def test_return_to_opening_preserves_last_usable_frame_even_when_held(self):
        frames = [bytes([60 + i]) for i in range(6)] + [bytes([65])] * 3
        self.assertEqual(_interval(frames, 5, keep_ending=True)[0], 4)
        self.assertEqual(_interval(frames + [bytes([0])], 5, keep_ending=True)[0], 4)

    def test_return_to_opening_removes_only_outlying_low_contrast_tail(self):
        opening = bytes([35, 205]) * 64
        frames = [opening] * 81 + [bytes([100, 140]) * 64] * 4
        quality = {}
        start, _ = _interval(frames, 80, keep_ending=True, report=quality)
        self.assertEqual((start, start + 80), (1, 81))
        self.assertEqual(quality["terminal_blend"]["excluded_frames"], 4)
        self.assertEqual(_interval([opening] * 85, 80, keep_ending=True)[0], 5)

    def test_trigger_bell_leads_actual_local_motion_even_when_planned_much_later(self):
        opening = bytes([85]) * (32 * 24)
        pose = bytearray(opening)
        for y in range(4, 12):
            pose[y * 32 + 12:y * 32 + 20] = bytes([155]) * 8
        frames = [opening] * 18 + [bytes(pose)] * 62
        # Ambient light shifts globally before the subject starts moving.
        frames[6:12] = [bytes([106]) * (32 * 24)] * 6
        shot = {"confirmed_shot": "门铃响后她才转头", "sound_cues": [{"kind": "bell", "at_seconds": 3.75}]}
        cue, = _timed_cues(shot, 16, [0] * 80, frames)
        self.assertEqual(cue["motion_onset_seconds"], 18 / 16)
        self.assertEqual(cue["at_seconds"], 1)
        self.assertEqual(cue["planned_seconds"], 3.75)

    def test_put_down_sound_follows_pickup_and_uses_later_settling_movement(self):
        shot = {"confirmed_shot": "拿起杯子再放回桌面。", "sound_cues": [
            {"kind": "cup", "at_seconds": 1.5, "description": "杯子碰台面"}]}
        motion = [0.2] * 40 + [0.6] * 8 + [4.0] * 16 + [0.25] * 16
        cue, = _timed_cues(shot, 16, motion, [])
        self.assertGreater(cue["at_seconds"], 3.5)
        self.assertLess(cue["at_seconds"], 4.5)
        self.assertEqual(cue["timing"], "motion_settles_in_return_phase")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "local FFmpeg tools required")
class RoughCutExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.sources = [self.base / f"take{i}.mp4" for i in (1, 2)]
        for color, path in zip(("red", "blue"), self.sources):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x80:r=16:d=0.125",
                            "-f", "lavfi", "-i", f"color={color}:s=64x80:r=16:d=1", "-filter_complex",
                            "[1:v]drawbox=x=0:y=0:w=32:h=80:c=white:t=fill[marked];"
                            "[0:v][marked]concat=n=2:v=1:a=0", "-c:v", "libx264", str(path)], check=True)
        self.plan = {"shots": [{"title": "开头", "duration_seconds": 1},
                               {"title": "反应", "duration_seconds": 1,
                                "sound_cues": [{"kind": "bell", "at_seconds": 0.25}]}]}
        self.dest = self.base / "v1"

    def test_real_cut_uses_usable_interval_order_and_timed_sound(self):
        files = assemble(self.plan, self.sources, self.dest, title="门外")
        edit = json.loads((self.dest / files["receipt"]).read_text(encoding="utf-8"))
        movie = self.dest / files["video"]
        tags = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "format_tags=title,comment", "-of", "json",
            str(movie)]))["format"]["tags"]
        self.assertEqual(tags["title"], "门外")
        self.assertEqual(tags.get("comment"), "本作品含 AI 生成内容")
        self.assertEqual(edit["output_frames"], 32)
        self.assertEqual(edit["duration_seconds"], 2)
        self.assertEqual([s["in_frame"] for s in edit["shots"]], [2, 2])
        self.assertEqual([s["timeline_start"] for s in edit["shots"]], [0, 1])
        self.assertEqual(edit["shots"][1]["sound"]["cues"][0]["at_seconds"], 0.25)
        self.assertEqual(edit["exports"]["video"]["sha256"], hashlib.sha256(movie.read_bytes()).hexdigest())
        self.assertEqual((self.dest / files["title"]).read_text(encoding="utf-8").strip(), "门外")
        self.assertTrue((self.dest / files["cover"]).is_file())
        before = movie.stat().st_mtime_ns
        self.assertEqual(files, assemble(self.plan, self.sources, self.dest, title="门外"))
        self.assertEqual(before, movie.stat().st_mtime_ns)
        with self.assertRaisesRegex(ValueError, "新的制作版本"):
            assemble(self.plan, self.sources, self.dest, title="另一个标题")
        rgb = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(movie), "-map", "0:v",
                                       "-vf", "scale=1:1,format=rgb24", "-f", "rawvideo", "pipe:1"])
        self.assertGreater(rgb[0], 240)
        self.assertGreater(rgb[16 * 3 + 2], 240)
        pcm = array("h", subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(movie), "-map", "0:a",
                                                  "-ar", "24000", "-ac", "1", "-f", "s16le", "pipe:1"]))
        # Compare decoded ambience to the metallic transient at 1.25 seconds.
        self.assertLess(max(abs(x) for x in pcm[24000:28500]), max(abs(x) for x in pcm[30000:33500]) / 2)

    def test_refuses_to_stretch_or_loop_a_short_source(self):
        self.plan["shots"][1]["duration_seconds"] = 3
        with self.assertRaisesRegex(ValueError, "源片时长"):
            assemble(self.plan, self.sources, self.dest, title="门外")
        self.assertFalse((self.dest / "rough-cut.mp4").exists())

    def test_scoped_prop_match_preserves_original_tracks_and_publishes_its_source(self):
        original = assemble(self.plan, self.sources, self.dest, title="门外")
        before = json.loads((self.dest / original["receipt"]).read_text(encoding="utf-8"))
        matched = dict(self.plan, prop_match={"reference_shot": 2, "shots": [1], "color": "蓝色"})
        other = self.base / "matched"

        def fake_prop(source, reference, target, *, color):
            self.assertEqual((source, reference, color), (*self.sources, "蓝色"))
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-vf", "negate",
                            "-c:v", "libx264", str(target)], check=True)
            return {"method": "test", "matched_frames": 18}

        with patch("videoengine.prop_match.match_static_prop", side_effect=fake_prop) as matcher:
            assemble(matched, self.sources, other, title="门外")
            assemble(matched, self.sources, other, title="门外")
            matcher.assert_called_once()
        after = json.loads((other / original["receipt"]).read_text(encoding="utf-8"))
        self.assertNotEqual(after["request_sha256"], before["request_sha256"])
        self.assertNotIn("prop_match", after["shots"][1])
        info = after["shots"][0]["prop_match"]
        self.assertEqual(info["reference_source_sha256"], hashlib.sha256(self.sources[1].read_bytes()).hexdigest())
        self.assertEqual(info["tracking"]["matched_frames"], 18)
        output = other / info["output"]["file"]
        self.assertEqual(info["output"]["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        revision = self.base / "revisions" / "third"
        with patch("videoengine.prop_match.match_static_prop", side_effect=AssertionError("unexpected redraw")):
            assemble_revision(matched, [self.sources[0], self.sources[0]], revision, title="门外",
                              source_dir=other, changed_indices=[2])
        reused = json.loads((revision / "edit.json").read_text(encoding="utf-8"))["shots"][0]["prop_match"]
        self.assertEqual((revision / reused["reference_source"]).resolve(), self.sources[1])
        self.assertEqual((revision / reused["output"]["file"]).read_bytes(), output.read_bytes())
        for a, b in zip(before["shots"], after["shots"]):
            for key in ("source_sha256", "in_frame", "out_frame_exclusive", "sound"):
                self.assertEqual(a[key], b[key])
        def pcm(folder):
            return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(folder / original["video"]),
                                            "-map", "0:a:0", "-f", "s16le", "pipe:1"])
        self.assertEqual(pcm(self.dest), pcm(other))
        with self.assertRaisesRegex(ValueError, "新的制作版本"):
            assemble(self.plan, self.sources, other, title="门外")

    def test_whole_cut_mirror_changes_both_shots_and_cover_and_preserves_audio(self):
        files = assemble(self.plan, self.sources, self.dest, title="镜像")
        flipped = dict(self.plan, horizontal_flip=True)
        with self.assertRaisesRegex(ValueError, "新的制作版本"):
            assemble(flipped, self.sources, self.dest, title="镜像")
        dest = self.base / "mirror"
        assemble(flipped, self.sources, dest, title="镜像")
        edit = json.loads((dest / files["receipt"]).read_text(encoding="utf-8"))
        self.assertTrue(edit["horizontal_flip"])
        self.assertTrue(all(s["picture_treatment"] == "hard_cut_horizontal_flip" for s in edit["shots"]))
        self.assertEqual([s["timeline_start"] for s in edit["shots"]], [0, 1])
        self.assertEqual([s["in_frame"] for s in edit["shots"]], [2, 2])
        for role, count in (("video", 32), ("cover", 1)):
            heights = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(dest / files[role]),
                    "-map", "0:v:0", "-vf", "scale=2:1:flags=area,format=gray", "-f", "rawvideo", "pipe:1"])
            self.assertEqual(len(heights), count * 2)
            for left, right in zip(heights[::2], heights[1::2]):
                self.assertGreater(right, left + 80)
        def pcm(folder):
            return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(folder / files["video"]),
                    "-map", "0:a:0", "-f", "s16le", "pipe:1"])
        self.assertEqual(pcm(self.dest), pcm(dest))

    def test_one_shot_recut_respects_legacy_ambience_until_full_recut(self):
        assemble(self.plan,self.sources,self.dest,title="原片")
        plan = dict(self.plan, creator_notes=[dict(content="全片有放映机声")])
        for picked in ([1], [1,2]):
            folder = self.base / ("scope"+str(len(picked)))
            assemble_revision(plan,self.sources,folder,title="重剪",source_dir=self.dest,changed_indices=picked)
            tracks=json.loads((folder/"edit.json").read_bytes())["shots"]
            self.assertEqual(["projector" in t["sound"] for t in tracks],[len(picked)==2]*2)

    def test_retake_keeps_cut_sound_and_flip_when_previous_shot_length_changes(self):
        base_plan = dict(self.plan, horizontal_flip=True)
        assemble(base_plan, self.sources, self.dest, title="镜像")
        parent = json.loads((self.dest / "edit.json").read_text(encoding="utf-8"))
        new_plan = {"shots": [dict(self.plan["shots"][0], duration_seconds=0.5), {"title":"保留"}]}
        dest = self.base / "v2"
        assemble_revision(new_plan, self.sources, dest, title="镜像", source_dir=self.dest, changed_indices=[1])
        new = json.loads((dest / "edit.json").read_text(encoding="utf-8"))
        old_cut, new_cut = parent["shots"][1], new["shots"][1]
        self.assertEqual((new_cut["timeline_start"], new_cut["timeline_end"]), (0.5, 1.5))
        for key in ("in_frame","out_frame_exclusive","source_sha256","sound","horizontal_flip","speed"):
            self.assertEqual(old_cut[key], new_cut[key])
        with self.assertRaisesRegex(ValueError, "素材"):
            assemble_revision(new_plan, list(reversed(self.sources)), self.base/"bad", title="镜像",
                              source_dir=self.dest, changed_indices=[1])
