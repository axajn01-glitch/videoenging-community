"""Frame-accurate acceptance controls for slips and same-slot assembly."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from videoengine import editing, rolling_cut, slip_cut


def sources(edit):
    return [dict(shot=t["shot"], source_sha256=t["source_sha256"]) for t in edit["shots"]]


class FixedWindow(unittest.TestCase):
    def setUp(self):
        self.edit = {"shots": [dict(shot=i, size=[128, 96], fps="16", source_frames=96, in_frame=4,
                                    out_frame_exclusive=84, timeline_start=5*(i-1), timeline_end=5*i,
                                    duration_seconds=5, source_sha256=str(i), sound=dict(cues=[]))
                               for i in (1, 2, 3)]}

    def test_fixed_duration_and_boundary_protections(self):
        old = deepcopy(self.edit)
        slot = slip_cut.limits(self.edit, 2)
        self.assertEqual((slot["minimum"], slot["maximum"]), (-4, 12))
        proof = slip_cut.apply(self.edit, 2, 4, sources=sources(old))
        self.assertEqual(proof["original_range"], [4, 84])
        self.assertEqual(proof["selected_range"], [8, 88])
        self.assertEqual(proof["timeline_range"], [80, 160])
        self.assertEqual(proof["review_pairs"], [1, 2])
        self.assertEqual(self.edit["shots"][::2], old["shots"][::2])
        self.assertEqual([rolling_cut.limits(self.edit, i)["cut_frame"] for i in (0, 1)], [80, 160])
        self.edit["shots"][1]["terminal_blend"] = dict(first_excluded_frame=90)
        self.assertEqual(slip_cut.limits(self.edit, 2)["maximum"], 2)
        self.edit["shots"][1]["opening_check"] = dict(latest_start_with_opening=8)
        self.assertEqual(slip_cut.limits(self.edit, 2)["maximum"], 0)
        self.assertEqual(slip_cut.apply(self.edit, 2, -8, sources=sources(old))["selected_range"], [0, 80])

    def test_donor_landing_survives_assembly_and_next_roll(self):
        from videoengine.edit_clock import map_frames
        donor = deepcopy(self.edit)
        active = self.edit["shots"][1]
        active["sound"]["cues"] = [dict(kind="cup", timing="planned_return_phase", at_seconds=4.125)]
        same_audio = deepcopy(active["sound"])
        segment = donor["shots"][1]
        segment.update(in_frame=0, out_frame_exclusive=94, speed=94/80,
                       frame_map=map_frames(0, 94, 80, 91),
                       action_event=dict(kind="cup", start_frame=38, contact_frame=91,
                                         end_frame=93, confidence=1.0))
        original = deepcopy(donor)
        slip_cut.apply(self.edit, 2, 0, donor=donor, sources=sources(donor))
        chosen = self.edit["shots"][1]
        self.assertEqual(rolling_cut.limits(self.edit, 1)["minimum"], 0)
        self.assertEqual(chosen["action_event"], segment["action_event"])
        self.assertIn(91, chosen["frame_map"])
        self.assertEqual(chosen["sound"]["cues"][0]["at_seconds"], 4.125)
        self.assertTrue(chosen["sound"]["cues"][0]["needs_review"])
        self.assertEqual(active["sound"], same_audio)
        self.assertEqual(donor, original)

    def test_slip_keeps_only_the_handles_outside_the_visible_action(self):
        track = self.edit["shots"][1]
        track["action_event"] = dict(start_frame=7, contact_frame=79, end_frame=81, confidence=.95)
        track["sound"]["cues"] = [dict(kind="cup", at_seconds=75/16, source_frame=79, display_frame=75)]
        limits = slip_cut.limits(self.edit, 2)
        self.assertEqual((limits["minimum"], limits["maximum"]), (-2, 3))
        for offset in (-3, 4):
            with self.assertRaises(ValueError):
                slip_cut.apply(self.edit, 2, offset, sources=sources(self.edit))
        for offset in (-2, 3):
            candidate = deepcopy(self.edit)
            slip_cut.apply(candidate, 2, offset, sources=sources(candidate))
            chosen = candidate["shots"][1]
            self.assertEqual(chosen["action_event"], track["action_event"])
            self.assertEqual(rolling_cut.limits(candidate, 1)["minimum"], max(-4, -2-offset))
            cue, = chosen["sound"]["cues"]
            self.assertEqual(cue["at_seconds"], 75/16)
            self.assertTrue(cue["needs_review"])
            self.assertNotIn("source_frame", cue)

    def test_reject_no_room_malformed_or_prop_corrected_window(self):
        for shift in (-5, 13, 1.5, True, 0):
            with self.assertRaises(ValueError):
                slip_cut.apply(self.edit, 2, shift, sources=sources(self.edit))
        self.edit["shots"][0].update(in_frame=0, out_frame_exclusive=80, source_frames=80)
        self.assertEqual(slip_cut.limits(self.edit, 1)["maximum"], 0)
        self.assertEqual(slip_cut.limits(self.edit, 1)["minimum"], 0)
        self.edit["shots"][2].update(prop_match={"reference_shot": 2})
        for shot in (0, 3, 4, False, None):
            with self.assertRaises(ValueError):
                slip_cut.limits(self.edit, shot)

    def test_assembly_keeps_active_sound_and_rejects_wrong_timebase_or_crop(self):
        donor = deepcopy(self.edit)
        with self.assertRaisesRegex(ValueError, "画面相同"):
            slip_cut.selection(self.edit, 2, donor)
        donor["shots"][1].update(source_sha256="other", horizontal_flip=True, sound={"mode": "无声"})
        for issue in (dict(fps="24"), dict(size=[96, 128]), dict(in_frame=1),
                      dict(timeline_start=2), dict(shot=1)):
            stale = deepcopy(donor)
            stale["shots"][1].update(issue)
            with self.assertRaises(ValueError):
                slip_cut.selection(self.edit, 2, stale)
        proof = slip_cut.apply(self.edit, 2, 0, donor=donor, sources=sources(donor))
        self.assertEqual(proof["kind"], "assembly")
        chosen = self.edit["shots"][1]
        self.assertEqual(chosen["source_sha256"], "other")
        self.assertTrue(chosen["horizontal_flip"])
        self.assertEqual(chosen["sound"], {"cues": []})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "local FFmpeg tools required")
class EncodedWindow(unittest.TestCase):
    def test_decode_frame_87_and_preserve_neighbours_and_audio(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            clips = []
            for i in (1, 2, 3):
                path = root / f"clip-{i}.mp4"
                # Four initial black frames force the normal cutter to select [4,84).
                editing._ffmpeg("-f", "lavfi", "-i", "testsrc2=s=128x96:r=16:d=6",
                                "-vf", f"hue=h={i*55},drawbox=c=black:t=fill:enable='lt(n,4)'",
                                "-c:v", "libx264", "-threads", "1", "-crf", "8", str(path))
                clips.append(path)
            plan = dict(shots=[dict(title=str(i), duration_seconds=5) for i in (1, 2, 3)])
            original = root / "adopted" / "rough-cut.mp4"
            editing.assemble(plan, clips, original.parent, title="三镜回归")
            edit = json.loads((original.parent / "edit.json").read_bytes())
            before = editing._sha(original)
            target = root / "candidate"
            rolling_cut.render(edit, clips, target, pair=1, offset=0, original=original,
                               window=dict(shot=2, offset=4, sources=sources(edit)))
            changed = json.loads((target / "edit.json").read_bytes())
            self.assertEqual(changed["rolling_cut"]["original_range"], [4, 84])
            self.assertEqual(changed["rolling_cut"]["selected_range"], [8, 88])
            self.assertEqual(changed["revision"]["changed_indices"], [2])
            result = target / "rough-cut.mp4"
            def pcm(path):
                return editing._ffmpeg("-i", str(path), "-map", "0:a:0", "-f", "s16le", "-")
            self.assertEqual(pcm(original), pcm(result))
            self.assertEqual(editing._sha(original), before)
            frames = editing._frames(result)
            self.assertEqual(len(frames), 240)
            for at, index, frame in ((79, 0, 83), (80, 1, 8), (159, 1, 87), (160, 2, 4)):
                source = editing._frames(clips[index])[frame]
                self.assertLess(sum(abs(x-y) for x, y in zip(frames[at], source))/len(source), 2)


if __name__ == "__main__":
    unittest.main()
