"""Moving source material and preserved endpoints for automatic cut decisions."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from videoengine import cut_match


def track(start, end, **extra):
    row = dict(in_frame=start, out_frame_exclusive=end, source_frames=40, size=[160, 96], fps="16")
    row.update(extra)
    return row


def scene(x, *, second=None):
    y = np.arange(96)[:, None]
    rgb = np.zeros((96, 160, 3), dtype=np.uint8)
    rgb[:] = (50 + y * 2 % 72)[:, :, None]
    rgb[:, 110:117] = (55, 76, 93)
    rgb[54:68, x:x + 16] = [220, 223, 205]
    if second is not None:
        rgb[54:68, second:second + 16] = [220, 223, 205]
    return Image.fromarray(rgb)


class MatchCuts(unittest.TestCase):
    def setUp(self):
        self.clips = {
            "left": [scene(18)] * 6,
            "right": [scene(48)] * 6,
            "hand": [scene(9 + 3 * i) for i in range(18)],
            "dark": [Image.new("RGB", (160, 96), "black")] * 12,
            "ambiguous": [scene(40, second=90)] * 6,
        }
        data = patch.object(cut_match.visual_match, "_frames", side_effect=self.decode)
        data.start()
        self.addCleanup(data.stop)

    def decode(self, name, start, end):
        return self.clips[name][start:end]

    def test_two_endpoints_choose_one_translation_and_retain_exact_length(self):
        start, end, why = cut_match.align_window(
            "hand", 0, 17, length=11, previous=("left", 5), following=("right", 0),
            fixed=True, preferred=0, head_slack=7, tail_slack=7, prop="white cup")
        self.assertEqual((start, end), (3, 13))
        self.assertEqual(why["status"], "aligned")
        for side in ("in", "out"):
            self.assertGreater(why["scores"][side]["before"], why["scores"][side]["after"])

    def test_fixed_length_does_not_trade_a_good_opening_for_the_next_cut(self):
        result = cut_match.align_window(
            "hand", 0, 17, length=11, previous=("hand", 0), following=("right", 0),
            fixed=True, preferred=0, head_slack=7, tail_slack=7)
        self.assertEqual(result[:2], (0, 10))

    def test_unknown_neighbours_do_not_change_preferred_take(self):
        result = cut_match.align_window(
            "hand", 0, 17, length=11, previous=("dark", 0), following=("dark", 0),
            fixed=True, preferred=2, head_slack=7, tail_slack=7)
        self.assertEqual(result[:2], (2, 12))
        self.assertEqual(result[2]["status"], "insufficient")

    def test_flexible_tail_keeps_the_required_hold_and_the_handoff_opening(self):
        # Position 13 would be the closest visual match, but the action needs
        # frames 0..15. Only the unprotected frames 16 and 17 may be dropped.
        result = cut_match.align_window(
            "hand", 0, 17, length=10, previous=("left", 5), following=("right", 0),
            head_slack=0, tail_slack=2)
        self.assertEqual(result[:2], (0, 15))
        self.assertEqual(cut_match.align_window(
            "hand", 0, 17, previous=("left", 5), length=10, head_slack=3, tail_slack=0
        )[:2], (3, 17))

    def test_clocks_cannot_read_outside_legal_window(self):
        for args in (dict(length=19), dict(fixed=True, length=17, preferred=4),
                     dict(head_slack=-1), dict(tail_slack=True), dict(previous=("left", -1))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                cut_match.align_window("hand", 0, 17, **args)
        with self.assertRaises(ValueError):
            cut_match.match_transition("hand", "right", track(0, 4, frame_map=[0, 1, 1, 3]), track(0, 5))

    def test_mapped_cut_uses_real_displayed_frames_and_flags_offset(self):
        outgoing = track(1, 6, speed=5/4, frame_map=[1, 3, 4, 5])
        incoming = track(0, 5, speed=5/4, frame_map=[0, 1, 3, 4])
        evidence = cut_match.match_transition("left", "right", outgoing, incoming, prop="桌上只有一只白色杯子")
        self.assertEqual(evidence["status"], "review")
        self.assertTrue(evidence["prop_detected"])
        self.assertEqual(evidence["prop"]["dx_px"], 30)
        self.assertEqual(evidence["prop"]["dy_px"], 0)
        self.assertEqual((evidence["left_frame"], evidence["right_frame"]), (5, 0))
        self.assertEqual(evidence["metrics"]["samples"], [4, 4])

    def test_different_segment_low_detail_and_ambiguous_props(self):
        first, second = track(0, 6), track(0, 6)
        status = cut_match.match_transition("left", "right", first, second,
                                           left_shot={"segment_index": 1}, right_shot={"segment_index": 2})
        self.assertEqual(status["status"], "independent")
        for name in ("dark", "ambiguous"):
            with self.subTest(name=name):
                check = cut_match.match_transition("left", name, first, second, prop="white cup")
                self.assertIn(check["status"], ("review", "insufficient"))
                self.assertFalse(check["prop_detected"])
        self.assertEqual(cut_match.match_transition("left", "left", first, second,
                                                    prop="白瓷杯")["status"], "matched")

    def test_requested_reframing_does_not_become_a_prop_jump_claim(self):
        a = {"segment_index": 1, "confirmed_shot": "固定中景，放回杯子。"}
        b = {"segment_index": 1, "confirmed_shot": "固定全景，站起来。"}
        verdict = cut_match.match_transition(
            "left", "right", track(0, 6), track(0, 6), prop="白色杯子", left_shot=a, right_shot=b)
        self.assertEqual(verdict["status"], "independent")
        self.assertFalse(verdict["same_framing"])
        self.assertFalse(verdict["position_comparable"])
        self.assertEqual(verdict["prop_shift_px"], 30)
        self.assertTrue(verdict["metrics"]["background"]["registered"])

    def test_linked_opening_uses_rendered_evidence_despite_planned_framing(self):
        a = {"segment_index": 1, "confirmed_shot": "固定中景，放回杯子。"}
        b = {"segment_index": 1, "confirmed_shot": "固定全景，站起来。"}
        def check(name, first, locked):
            return cut_match.match_transition(
                "left", name, track(0, 6), dict(track(first, 6), source_opening_locked=locked),
                prop="白色杯子", left_shot=a, right_shot=b)
        aligned = check("left", 0, True)
        self.assertTrue(aligned["linked_opening_match"])
        self.assertFalse(aligned["same_framing"])
        self.assertEqual(aligned["status"], "matched")
        for other in (check("left", 1, True), check("left", 0, False), check("right", 0, True)):
            self.assertNotIn("linked_opening_match", other)
            self.assertNotEqual(other["status"], "matched")

    def test_reverse_angle_and_change_of_setting_bypass_measurement(self):
        a = {"segment_index": 1, "setting": "小屋"}
        for b in ({"segment_index": 1, "setting": "海边"}, {"segment_index": 1, "framing": "反打"}):
            with self.subTest(other=b):
                verdict = cut_match.match_transition(
                    "missing", "missing", track(0, 6), track(0, 6), left_shot=a, right_shot=b)
                self.assertEqual(verdict["status"], "independent")

    def test_no_auto_alignment_across_an_unrelated_background_or_camera_pan(self):
        np_rng = np.random.default_rng(41)
        gray = np_rng.integers(20, 136, (96, 160), dtype=np.uint8)
        moving = [Image.fromarray(np.repeat(np.roll(gray, i*3, 1)[:, :, None], 3, axis=2)) for i in range(4)]
        self.clips.update(pan=moving, held=[moving[-1]]*4)
        check = cut_match.match_transition("pan", "held", track(0, 4), track(0, 4))
        self.assertEqual(check["status"], "insufficient")
        self.assertTrue(check["metrics"]["moving_texture"])
        self.assertFalse(check["position_comparable"])
        self.assertEqual(cut_match.align_window(
            "hand", 0, 17, previous=("pan", 1), head_slack=6, tail_slack=6,
            fixed=True, length=12, preferred=2)[0], 2)
        check = cut_match.match_transition("hand", "held", track(0, 4), track(0, 4))
        self.assertEqual(check["status"], "insufficient")
        self.assertFalse(check["position_comparable"])

    def test_flip_uses_display_position_and_never_moves_content(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "not-written.mp4"
            status = cut_match.match_transition(
                "left", "left", track(0, 6), track(0, 6, horizontal_flip=True), output,
                prop="白色杯子", allow_correction=True)
            self.assertNotEqual(status["status"], "matched")
            self.assertFalse(output.exists())


@unittest.skipUnless(shutil.which("ffmpeg"), "local FFmpeg needed")
class EncodedCut(unittest.TestCase):
    def test_display_frames_drive_the_match_without_touching_either_original(self):
        frames = [scene(18)] * 4 + [scene(9 + 3*i) for i in range(18)] + [scene(48)] * 4
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"接点.mp4"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", "160x96", "-r", "16", "-i", "pipe:0", "-an", "-c:v", "libx264",
                            "-g", "9", "-bf", "2", "-crf", "8", "-pix_fmt", "yuv420p", str(path)],
                           input=np.stack(frames).tobytes(), check=True)
            digest = hashlib.sha256(path.read_bytes()).digest()
            result = cut_match.align_window(path, 4, 21, length=11, previous=(path, 3),
                                            following=(path, 22), head_slack=7, tail_slack=7,
                                            fixed=True, preferred=4, prop="白色搪瓷杯")
            self.assertEqual(result[:2], (7, 17))
            risk = cut_match.match_transition(path, path, track(0, 4), track(22, 26), prop="白色搪瓷杯")
            self.assertEqual(risk["status"], "review")
            self.assertAlmostEqual(risk["prop_shift_px"], 30, delta=1)
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)


if __name__ == "__main__":
    unittest.main()
