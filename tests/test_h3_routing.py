import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from videoengine import editing, h3, media, retake
from videoengine.media import _video_backend
from videoengine.planner import _requested_count


class LocalModelSelection(unittest.TestCase):
    def test_continuous_retake_samples_h3_video_with_its_original_audio_latent(self):
        flow = h3.graph("pause and lift", "opening.png", 1, 480, 640, 141)
        h3.condition_settled_pose(flow, "approved_end.png", 120, "released_prop")
        h3.condition_continuous(flow, "complete-guide.mp4")
        self.assertEqual(flow["40"]["inputs"]["file"], "complete-guide.mp4")
        self.assertEqual(flow["42"]["inputs"]["vae"], ["4", 0])
        self.assertEqual(flow["43"]["inputs"]["av_latent"], ["8", 1])
        self.assertEqual(flow["44"]["inputs"], {"video_latent": ["42", 0], "audio_latent": ["43", 1]})
        self.assertEqual(flow["13"]["inputs"]["latent_image"], ["44", 0])
        self.assertEqual(flow["11"]["inputs"]["denoise"], 0.08)
        self.assertEqual(flow["8"]["inputs"]["first_frame"], ["17", 0])
        self.assertEqual(flow["8"]["inputs"]["last_frame"], ["70", 0])
        self.assertFalse(any(n["class_type"] == "MiniMaxH3AddGuide" for n in flow.values()))

    def test_unobserved_source_trajectory_preserves_existing_h3_strategy(self):
        receipt = {"reaction_end_reference": {"applied": True}}
        shot = {"selected_frame": {"version": 1}, "end_pose_role": "released_prop"}
        with (
            patch.object(media, "_settled_pose") as settled,
            patch.object(
                media, "_h3_continuous_control", side_effect=retake.MotionGuideUnavailable("unobserved")
            ),
            patch.object(media, "_h3_retake_control") as sparse,
        ):
            media._directed_h3_controls(
                None, {}, shot, "old", None, None, receipt, False, 141, 120, "end", None
            )
        self.assertEqual(receipt["continuous_guide_fallback"], "unobserved")
        sparse.assert_called_once()
        self.assertEqual(settled.call_count, 2)

    def test_pose_hold_only_for_waiting_without_a_subsequent_action(self):
        self.assertTrue(media._held_wait({"confirmed_shot": "固定全景，她坐着安静等人。"}))
        self.assertFalse(media._held_wait({"confirmed_shot": "固定中景，女孩低头等待，然后抬头望向门口。"}))
        self.assertFalse(media._held_wait({"confirmed_shot": "女孩安静等人。", "camera": "摄影机推近。"}))
        self.assertFalse(media._held_wait({"confirmed_shot": "固定机位，她站在门边安静等人。"}))
        flow = h3.graph("quiet wait", "selected.png", 7, 480, 640, 141)
        times = h3.condition_wait(flow, 120)
        self.assertEqual(times, [60, 119])
        self.assertTrue(
            all(
                n["inputs"]["image"] == ["17", 0]
                for n in flow.values()
                if n["class_type"] == "MiniMaxH3AddGuide"
            )
        )

    def test_legacy_retake_and_h3_retake_follow_the_source_backend(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "shot.mp4"
            source.write_bytes(b"registered source fixture")
            record = source.with_name("receipt.json")
            record.write_text(json.dumps({"video_backend": "h3", "video": {"sha256": media._sha(source)}}))
            self.assertEqual(_video_backend({}, source), "h3")
            record.write_text(json.dumps({"video_backend": "wan", "video": {"sha256": media._sha(source)}}))
            self.assertEqual(_video_backend({}, source), "wan")

    def test_timing_guides_feed_the_h3_sampler_without_replacing_the_selected_first_frame(self):
        flow = h3.graph("Pause before contact", "adopted.png", 7, 480, 640, 141)
        cues = [{"frame": 18, "length": 22}, {"frame": 79, "length": 1}, {"frame": 119, "length": 1}]
        h3.condition_retake(flow, "derived-timing.mp4", cues)
        self.assertEqual(flow["17"]["inputs"]["image"], "adopted.png")
        self.assertEqual(flow["8"]["inputs"]["first_frame"], ["17", 0])
        self.assertEqual(flow["40"]["inputs"]["file"], "derived-timing.mp4")
        controls = [v for v in flow.values() if v["class_type"] == "MiniMaxH3AddGuide"]
        self.assertEqual([v["inputs"]["frame_idx"] for v in controls], [18, 79, 119])
        self.assertEqual(flow[flow["9"]["inputs"]["conditioning"][0]], controls[-1])

    def test_h3_conversion_keeps_native_trim_handles(self):
        src = Path(__file__).resolve().parents[1] / "benchmark/h3-retest/cup-01/h3.mp4"
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "timeline.mp4"
            stream = media.h3_timeline_source(src, dest, 16)
            self.assertEqual(stream["nb_frames"], "83")  # 124 frames at 24 fps, complete take.
            frames = editing._frames(dest)
            check = {}
            first, _ = editing._interval(frames, 80, True, check, full_h3_fps=16)
            self.assertEqual(first + 80, len(frames))
            self.assertLess(first, check["opening_check"]["first_sustained_motion_frame"])

    def test_terminal_reference_is_a_distinct_adopted_image(self):
        flow = h3.graph("turn then hold", "selected-opening.png", 7, 480, 640, 141)
        self.assertEqual(
            h3.condition_settled_pose(flow, "confirmed-adjacent.png", 120, "reaction"), [83, 140]
        )
        self.assertEqual(flow["8"]["inputs"]["first_frame"], ["17", 0])
        self.assertEqual(flow["8"]["inputs"]["last_frame"], ["70", 0])
        self.assertEqual(flow["70"]["inputs"]["image"], "confirmed-adjacent.png")
        self.assertEqual(flow["9"]["inputs"]["conditioning"], ["71", 0])
        flow = h3.graph("lift and release", "selected-opening.png", 8, 480, 640, 141)
        self.assertEqual(
            h3.condition_settled_pose(
                flow, "released.png", 120, "released_prop", {"load_image": "peak.png", "frame": 64}
            ),
            [112, 140],
        )
        self.assertEqual(flow["71"]["inputs"]["positive"], ["73", 0])

    def test_sound_cues_follow_the_visible_action_in_measured_h3_clips(self):
        root = Path(__file__).resolve().parents[1]
        reaction = editing._face_reaction(root / "benchmark/h3-first-frame/h3.mp4", 0, 120, 24)
        self.assertIsNotNone(reaction)
        self.assertTrue(0.75 <= reaction["frame"] / 24 <= 1.5)
        self.assertGreater(reaction["region_xyxy"][1], 20)
        cup = retake.cup_travel(root / "benchmark/h3-retest/cup-02/h3.mp4", 0, 120, 24, "红色带柄杯")
        self.assertIsNotNone(cup)
        self.assertTrue(3.85 <= cup["set_down_frame"] / 24 <= 4.35)
        self.assertLess(cup["peak_lift_frame"], cup["set_down_frame"])

    def test_table_contact_wording_uses_measured_touchdown(self):
        shot = {
            "confirmed_shot": "左手提起红杯，再放回原处。",
            "sound_cues": [{"kind": "cup", "description": "杯底碰桌声", "at_seconds": 4.1}],
        }
        with patch.object(retake, "cup_travel", return_value={"set_down_frame": 61}):
            cue = editing._timed_cues(shot, 16, [0] * 80, [b""] * 80, source="source.mp4", prop="红杯")[0]
        self.assertEqual(cue["at_seconds"], 61 / 16)
        self.assertEqual(cue["timing"], "tracked_cup_base_returns_to_rest")

    def test_single_continuous_reaction_remains_one_shot(self):
        instruction = "全片只有这一个镜头：女孩低头，抬眼，再转向门口。"
        self.assertEqual(_requested_count([{"role": "user", "content": instruction}]), 1)

    @patch("videoengine.h3.installed", return_value=True)
    def test_scope_and_explicit_override(self, available):
        for action, backend in [
            ("女孩听见门铃，抬眼转头并停住。", "h3"),
            ("她用左手拿起杯子并放回原位。", "h3"),
            ("她看向门口，站起走出咖啡馆。", "wan"),
            ("女孩提起箱子再放下。", "wan"),
            ("白猫听到响声转头。", "wan"),
        ]:
            with self.subTest(action=action):
                self.assertEqual(_video_backend({"confirmed_shot": action}, None), backend)
        shot = {"confirmed_shot": "女孩抬眼转头"}
        self.assertEqual(_video_backend(dict(shot, video_model="wan"), None), "wan")
        self.assertEqual(_video_backend(shot, "prior.mp4"), "wan")
        available.return_value = False
        self.assertEqual(_video_backend(shot, None), "wan")
