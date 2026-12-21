"""True rolling edits, with media decoded from local files, no generation or external data."""

from array import array
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from videoengine import editing, rolling_cut


def _ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", *map(str, args)])


def _audio(movie):
    return _ff("-i", movie, "-map", "0:a:0", "-ar", "48000", "-ac", "1", "-f", "s16le", "pipe:1")


def _rgb(movie):
    pixels = _ff("-i", movie, "-map", "0:v:0", "-vf", "scale=8:4:flags=area,format=rgb24",
                 "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1")
    return [pixels[i+27:i+30] + pixels[i+42:i+45] for i in range(0, len(pixels), 96)]


def _read(directory):
    return json.loads((directory / "edit.json").read_bytes())


class Bounds(unittest.TestCase):
    def setUp(self):
        self.edit = {"shots": [
            dict(shot=1, fps="24000/1001", in_frame=0, out_frame_exclusive=7, source_frames=10),
            dict(shot=2, fps="24000/1001", in_frame=3, out_frame_exclusive=9, source_frames=10)]}

    def test_full_handles_and_excluded_tail(self):
        b = rolling_cut.limits(self.edit, 0)
        self.assertEqual((b["minimum"], b["maximum"], b["cut_frame"]), (-3, 3, 7))
        self.assertEqual(b["seconds"], float(13 / Fraction("24000/1001")))
        self.edit["shots"][0]["terminal_blend"] = {"first_excluded_frame": 9}
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 2)
        self.edit["shots"][1]["opening_check"] = {"latest_start_with_opening": 4}
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 1)

    def test_protect_incoming_onset_and_map_source_to_display_time(self):
        incoming = self.edit["shots"][1]
        incoming["action_event"] = dict(kind="motion", start_frame=5, end_frame=8, confidence=.95)
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 2)
        incoming.update(frame_map=[3, 4, 6, 7, 8], speed=6/5)
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 1)
        incoming["action_event"]["start_frame"] = 6
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 2)
        incoming["opening_check"] = {"latest_start_with_opening": 3}
        self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 0)

    def test_action_outside_the_selection_and_unconfirmed_motion_leave_handles(self):
        incoming = self.edit["shots"][1]
        for event in ({"start_frame": 0, "end_frame": 2},
                      {"start_frame": 3, "end_frame": 8, "confidence": 0}):
            incoming["action_event"] = event
            self.assertEqual(rolling_cut.limits(self.edit, 0)["maximum"], 3)
        for event in ({"start_frame": 7, "end_frame": 5},
                      {"start_frame": True, "end_frame": 7},
                      {"start_frame": 4, "end_frame": 5, "contact_frame": 3}):
            incoming["action_event"] = event
            with self.assertRaises(ValueError):
                rolling_cut.limits(self.edit, 0)

    def test_one_frame_minimum_on_both_sides(self):
        self.edit["shots"][0]["in_frame"] = 6
        self.edit["shots"][1]["out_frame_exclusive"] = 4
        b = rolling_cut.limits(self.edit, 0)
        self.assertEqual((b["minimum"], b["maximum"]), (0, 0))

    def test_rejects_conflicting_timelines_bad_pair_or_invalid_metadata(self):
        for pair in [-1, 1, 0.0, True, None]:
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                rolling_cut.limits(self.edit, pair)
        for key, val in [("shot", 1), ("in_frame", -1), ("out_frame_exclusive", 11),
                         ("speed", 2), ("timeline_start", .1), ("horizontal_flip", "no"),
                         ("fps", 24), ("fps", "1/0"), ("fps", 0), ("fps", True)]:
            new = deepcopy(self.edit)
            new["shots"][1][key] = val
            with self.subTest(key=key, val=val), self.assertRaises(ValueError):
                rolling_cut.limits(new, 0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires local FFmpeg tools")
class RealEdits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.sources = [cls.root / f"镜头 {i}.mp4" for i in range(3)]
        for path, color in zip(cls.sources, ["red", "green", "blue"]):
            _ff("-f", "lavfi", "-i", f"color=c={color}:s=96x64:r=16:d=2", "-vf",
                "drawbox=x=0:y=0:w=48:h=64:c=white:t=fill", "-c:v", "libx264", path)
        cls.music = cls.root / "music.wav"
        _ff("-f", "lavfi", "-i", "sine=frequency=390:duration=0.8", "-ar", "48000", "-ac", "2", cls.music)
        cls.original = cls.root / "v1" / "rough-cut.mp4"
        cls.plan = {"horizontal_flip": True, "shots": [
            {"title": "1", "duration_seconds": 1},
            {"title": "2", "duration_seconds": 1, "sound_cues": [{"kind": "bell", "at_seconds": .875}]},
            {"title": "3", "duration_seconds": 1, "return_to_opening": True}]}
        editing.assemble(cls.plan, cls.sources, cls.original.parent, title="清晨")
        cls.edit = _read(cls.original.parent)

    def dest(self, name):
        return self.root / self._testMethodName / name

    def test_move_boundary_both_directions_and_restore(self):
        before = deepcopy(self.edit)
        original_rgb, original_audio = _rgb(self.original), _audio(self.original)
        receipt = (self.original.parent / "edit.json").read_bytes()
        out = self.dest("提前")
        files = rolling_cut.render(self.edit, self.sources, out, pair=1, offset=-6, original=self.original)
        self.assertEqual(files, editing.FILES)
        tags = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "format_tags=title,comment", "-of", "json",
            str(out / files["video"])]))["format"]["tags"]
        self.assertEqual(tags["title"], "清晨")
        self.assertEqual(tags.get("comment"), "本作品含 AI 生成内容")
        self.assertEqual(self.edit, before)
        self.assertEqual(receipt, (self.original.parent / "edit.json").read_bytes())
        next_edit = _read(out)
        self.assertEqual(next_edit["revision"]["parent_edit_sha256"], hashlib.sha256(receipt).hexdigest())
        self.assertEqual(next_edit["exports"]["cover"], self.edit["exports"]["cover"])
        self.assertEqual(next_edit["rolling_cut"]["new_cut_frame"], 26)
        for role in ("video", "title", "cover"):
            self.assertEqual(editing._sha(out / files[role]), next_edit["exports"][role]["sha256"])
        self.assertEqual([t["timeline_start"] for t in next_edit["shots"]], [0, 1, 26/16])
        self.assertEqual([t["in_frame"] for t in next_edit["shots"]], [0, 0, 10])
        self.assertEqual([t["out_frame_exclusive"] for t in next_edit["shots"]], [16, 10, 32])
        self.assertEqual(next_edit["shots"][2]["sound"]["cues"][0]["at_seconds"], .25)
        self.assertEqual(next_edit["duration_seconds"], 3)
        self.assertEqual(_audio(out / files["video"]), original_audio)
        rgb = _rgb(out / files["video"])
        self.assertEqual(len(rgb), 48)
        for i, frame in enumerate(rgb):
            self.assertGreater(min(frame[3:]), 230)  # white half remains mirrored to the right
            self.assertEqual(max(range(3), key=lambda j: frame[j]), 0 if i < 16 else 1 if i < 26 else 2)
        other = self.dest("复原")
        rolling_cut.render(next_edit, self.sources, other, pair=1, offset=6, original=out / files["video"])
        self.assertEqual(_rgb(other / files["video"]), original_rgb)
        self.assertEqual(_audio(other / files["video"]), original_audio)
        self.assertEqual(_read(other)["shots"][1]["sound"]["cues"][0]["at_seconds"], .875)

    def test_actual_source_handles_checked_even_with_recorded_digest(self):
        d = self.dest("stale-frames")
        shutil.copytree(self.original.parent, d)
        edit = _read(d)
        edit["shots"][0]["source_frames"] += 1
        (d / "edit.json").write_text(json.dumps(edit), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "可解码帧数"):
            rolling_cut.render(edit, self.sources, self.dest("stale-out"), pair=1,
                               offset=1, original=d / "rough-cut.mp4")

    def test_fractional_rate_first_single_frame_and_cover(self):
        base = self.dest("fractional")
        base.parent.mkdir()
        sources = [self.dest("a.mp4"), self.dest("b.mp4")]
        for path, color in zip(sources, ["green", "blue"]):
            _ff("-f", "lavfi", "-i", f"color=c={color}:s=96x64:r=24000/1001:d=2",
                "-c:v", "libx264", path)
        plan = {"shots": [self.plan["shots"][i] for i in (0, 2)]}
        editing.assemble(plan, sources, base, title="测试", sound="无声")
        out = self.dest("fractional-child")
        rolling_cut.render(_read(base), sources, out, pair=0, offset=-23,
                           original=base / "rough-cut.mp4", music=self.music)
        edit = _read(out)
        self.assertEqual(edit["output_frames"], 48)
        self.assertEqual(edit["shots"][1]["timeline_start"], 1001 / 24000)
        self.assertEqual(len(_rgb(out / "rough-cut.mp4")), 48)
        cover = _rgb(out / editing.FILES["cover"])[0]
        self.assertGreater(cover[1], cover[2])

    def test_one_frame_output_and_short_music(self):
        out = self.dest("one")
        rolling_cut.render(self.edit, self.sources, out, pair=1, offset=-15,
                           original=self.original, music=self.music)
        movie = out / "rough-cut.mp4"
        frame = _rgb(movie)
        self.assertEqual(len(frame), 48)
        self.assertGreater(frame[16][1], 110)
        self.assertGreater(frame[17][2], 220)
        self.assertEqual(_read(out)["music_mix"]["base_audio"]["sha256"], editing._sha(out / "mix-base.m4a"))
        self.assertNotEqual(_audio(movie), _audio(self.original))
        # After the short score finishes, each speaker retains the original level.
        tail = array("h", _audio(self.original))[-48000:]
        stereo = array("h", _ff("-i", movie, "-map", "0:a:0", "-f", "s16le", "pipe:1"))[-96000:]
        energy = sum(x*x for x in tail)
        for channel in (0, 1):
            self.assertAlmostEqual(sum(x*x for x in stereo[channel::2]) / energy, 1, delta=.15)

    def test_replace_music_not_double_mix_then_keep(self):
        out = self.dest("a")
        rolling_cut.render(self.edit, self.sources, out, pair=1, offset=0, original=self.original, music=self.music)
        refreshed = self.dest("b")
        rolling_cut.render(_read(out), self.sources, refreshed, pair=1, offset=0, original=out / "rough-cut.mp4",
                           music=self.music)
        self.assertEqual(_audio(out / "rough-cut.mp4"), _audio(refreshed / "rough-cut.mp4"))
        self.assertEqual(_audio(self.original), _audio(out / "mix-base.m4a"))
        final = self.dest("c")
        rolling_cut.render(_read(refreshed), self.sources, final, pair=1, offset=3,
                           original=refreshed / "rough-cut.mp4")
        self.assertEqual(_audio(final / "rough-cut.mp4"), _audio(refreshed / "rough-cut.mp4"))
        self.assertEqual(_read(final)["music_mix"], _read(refreshed)["music_mix"])
        (final / "mix-base.m4a").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            rolling_cut.render(_read(final), self.sources, self.dest("d"), pair=1, offset=0,
                               original=final / "rough-cut.mp4", music=self.music)

    def test_original_silent_or_music_only(self):
        silent = self.dest("silent")
        editing.assemble(self.plan, self.sources, silent, title="无声", sound="无声")
        out = self.dest("copy")
        rolling_cut.render(_read(silent), self.sources, out, pair=1, offset=2, original=silent / "rough-cut.mp4")
        audio = _ff("-i", out / "rough-cut.mp4", "-map", "0:a?", "-map", "0:v:0", "-c", "copy",
                    "-f", "framemd5", "pipe:1")
        self.assertNotIn(b"audio", audio)
        scored = self.dest("music")
        rolling_cut.render(_read(out), self.sources, scored, pair=1, offset=0,
                           original=out / "rough-cut.mp4", music=self.music)
        pcm = _audio(scored / "rough-cut.mp4")
        self.assertNotEqual(set(pcm[:30000]), {0})
        self.assertEqual(set(pcm[-30000:]), {0})
        self.assertIsNone(_read(scored)["music_mix"]["base_audio"])

    def test_rejects_bad_frames_source_receipt_or_overwrite(self):
        for offset in [-16, 16, False, 2.0]:
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                rolling_cut.render(self.edit, self.sources, self.dest("fail"), pair=1, offset=offset,
                                   original=self.original)
        self.assertFalse(self.dest("fail").exists())
        with self.assertRaisesRegex(ValueError, "新版本"):
            rolling_cut.render(self.edit, self.sources, self.original.parent, pair=1,
                               offset=-1, original=self.original)
        with self.assertRaisesRegex(ValueError, "源片"):
            rolling_cut.render(self.edit, self.sources[::-1], self.dest("inputs"), pair=1,
                               offset=-1, original=self.original)
        self.assertFalse((self.dest("inputs") / "edit.json").exists())
        with self.assertRaisesRegex(ValueError, "回执"):
            rolling_cut.render(dict(self.edit, title="different"), self.sources, self.dest("stale"),
                               pair=1, offset=-1, original=self.original)
