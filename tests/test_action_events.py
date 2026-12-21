"""Full-take event measurements from small local encodes with known motion."""
import json
from pathlib import Path
import tempfile
import unittest

import av
import numpy as np

from videoengine.action_events import observe, prop_boxes


class ActionEvents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.movie = Path(tmp.name) / "test.mp4"

    def encode(self, frames, fps):
        with av.open(str(self.movie), "w") as output:
            stream = output.add_stream("libx264", rate=fps)
            stream.width = frames[0].shape[1]
            stream.height = frames[0].shape[0]
            stream.pix_fmt = "yuv420p"
            stream.options = {"preset": "ultrafast", "crf": "15"}
            for pixels in frames:
                frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
                output.mux(stream.encode(frame))
            output.mux(stream.encode())

    @staticmethod
    def lift(count, contact, *, x=32, y=88, rgb=(234, 231, 225), height=114, width=176,
             occluded=(), duplicate=False):
        images = []
        # Both the moving prop and a larger stationary distractor are the same colour.
        for i in range(count):
            image = np.full((height, width, 3), 98, dtype=np.uint8)
            image[6:27, 66:100] = rgb
            rise = max(0, min(24, (i-6)*2, (contact-i)*2))
            if i not in occluded:
                image[y-14-rise:y-rise, x:x+16] = rgb
            if duplicate:
                image[y-14-rise:y-rise, x+86:x+102] = rgb
            images.append(image)
        return images

    def detect(self, frames, fps=16, prop="白色搪瓷杯", action="拿起杯子，停一拍再放回桌上"):
        self.encode(frames, fps)
        return observe(self.movie, {"action": action}, fps, len(frames), prop)

    def test_preserves_full_late_return_on_multiple_clocks_and_positions(self):
        for fps, count, position, x in [(12, 46, 42, 14), (24, 77, 62, 131), (16, 65, 39, 37)]:
            with self.subTest(fps=fps, position=position):
                event = self.detect(self.lift(count, position, x=x), fps)
                self.assertEqual(event["contact_frame"], position)
                self.assertEqual(event["kind"], "cup")
                self.assertGreater(event["end_frame"], position)
                self.assertLess(event["end_frame"], count)
                self.assertLess(event["start_frame"], event["evidence"]["peak_frame"])
                self.assertEqual(event["evidence"]["observed_frames"], count)
                self.assertAlmostEqual(event["evidence"]["closing_box"][0], x, delta=1)
                self.assertTrue(.65 <= event["confidence"] <= 1)
                json.dumps(event, allow_nan=False)

    def test_red_and_portrait(self):
        event = self.detect(self.lift(52, 47, x=10, y=140, width=104, height=180, rgb=(201, 20, 25)),
                            prop="红色带柄杯")
        self.assertEqual(event["contact_frame"], 47)
        self.assertEqual(event["evidence"]["color"], "red")
        self.assertIsNone(observe(self.movie, {"action": "放回"}, 24, 52, "红色杯"))
        self.assertIsNone(observe(self.movie, {"action": "放回"}, 16, 51, "红色杯"))

    def test_colour_is_bound_to_the_object_not_the_costume(self):
        image = self.lift(1, 55)[0]
        self.assertIn((32, 74, 48, 88), prop_boxes(image, "穿红衣，白色搪瓷杯放在桌上"))
        self.assertIn((32, 74, 48, 88), prop_boxes(image, "a white enamel mug on the desk"))
        self.assertFalse(prop_boxes(image, "衣服是白色，桌上放着杯子"))

    def test_static_interrupted_and_ambiguous_returns_do_not_get_synthetic_contact(self):
        for name,frames in {
            "static": self.lift(1, 45)*50,
            "still falling": self.lift(44, 45),
            "obscured near landing": self.lift(54, 45, occluded=range(43, 48)),
            "ambiguous": self.lift(54, 45, duplicate=True),
            "lost before returning": self.lift(54, 45, occluded=range(20, 34)),
        }.items():
            with self.subTest(case=name):
                self.assertIsNone(self.detect(frames))

    def test_general_motion_does_not_imply_prop_contact(self):
        moving = self.lift(60, 48)
        event = self.detect(moving, prop="", action="手臂伸出，缓慢收回并停住。")
        self.assertEqual(event["kind"], "motion")
        self.assertIsNone(event["contact_frame"])
        self.assertGreaterEqual(event["end_frame"], 48)
        self.assertIsNone(self.detect(moving[:1]*60, prop="", action="手停住。"))
        self.assertIsNone(self.detect(moving, prop="", action="空镜。"))
        self.assertIsNone(self.detect(moving, prop="", action="不要离开。"))

    def test_scene_change_and_single_frame_flash_are_not_an_action(self):
        footage = self.lift(60, 48)
        footage[27] = np.zeros_like(footage[0])
        self.assertIsNone(self.detect(footage))
        still = self.lift(1, 45)[0]
        self.assertIsNone(self.detect([still]*20 + [still+15] + [still]*20, prop="", action="主角停下。"))


    def test_unnamed_colour_requires_a_unique_lift(self):
        for rgb in [(229, 222, 228), (219, 28, 63)]:
            event = self.detect(self.lift(60, 49, rgb=rgb), prop="水杯")
            self.assertIsNotNone(event)
            self.assertEqual(event["contact_frame"], 49)
            self.assertFalse(event["evidence"]["explicit_color"])
        self.assertIsNone(self.detect(self.lift(60, 49, duplicate=True), prop="杯"))

    def test_negated_return_never_moves_a_contact(self):
        for command in ("右手拿着杯子，不要放回。", "杯子不落桌，始终拿在手中。",
                        "提起杯子，不要把它放到桌上。", "do not set the mug down"):
            self.assertIsNone(self.detect(self.lift(60, 49), action=command))

    def test_camera_pan_is_not_a_lift(self):
        scene = self.lift(1, 40)[0]
        rng = np.random.default_rng(123)
        # A textured background, mug and foreground move together, then return.
        backdrop = rng.integers(45, 120, scene.shape[:2], dtype=np.uint8)[..., None]
        scene = np.where((scene == 98).all(axis=2, keepdims=True), backdrop, scene)
        footage = [np.roll(scene, -max(0, min(24, (i-6)*2, (44-i)*2)), axis=0) for i in range(60)]
        self.assertIsNone(self.detect(footage))

    def test_no_fabricated_contact_on_wrong_speed_or_still(self):
        footage = self.lift(1, 48)*40
        self.assertIsNone(self.detect(footage, prop="水杯"))
        self.assertIsNone(observe(self.movie, {"action":"拿起白杯放回"}, float("nan"), 40))
        self.assertIsNone(observe(self.movie, {"action":"拿起白杯放回"}, 16, 0))

    def test_near_landing_stays_two_pixels_above_the_floor(self):
        # A nearly landed object is still moving; preserve its last approach.
        frames = self.lift(59, 52)
        event = self.detect(frames)
        self.assertEqual(event["contact_frame"], 52)
        self.assertGreaterEqual(event["evidence"]["required_hold"], 3)
        self.assertGreaterEqual(event["evidence"]["settled_frames"], 3)
        self.assertGreater(event["end_frame"], event["contact_frame"]+1)

    def test_pixel_jitter_after_release_does_not_postpone_the_impact(self):
        frames = []
        for i in range(66):
            image = np.full((192, 192, 3), 96, np.uint8)
            base = 142-max(0, min(42, (i-8)*3, (52-i)*3))
            if i in (57, 58):
                base -= 2
            if i > 60:
                base += 2
            image[base-38:base, 42:75] = 228
            frames.append(image)
        event = self.detect(frames, fps=24)
        self.assertIsNotNone(event)
        self.assertEqual(event["contact_frame"], 52)

    def test_different_viewpoint_or_camera_choreography_is_not_contact(self):
        frames = self.lift(55, 45)
        for image in frames[24:]:
            image[:] = np.flip(image, axis=1).copy()
        self.assertIsNone(self.detect(frames))

if __name__ == "__main__":
    unittest.main()
