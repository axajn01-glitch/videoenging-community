import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw

from videoengine import edit_guides, first_frame_editor


class FirstFrameEditGuideTests(unittest.TestCase):
    def test_window_edges_never_reverse_in_pullback_hint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gradient.png"
            x = np.linspace(0, 255, 160, dtype=np.uint8)
            Image.fromarray(np.tile(x, (192, 1))).convert("RGB").save(path)
            guide, _, _ = edit_guides.layout(path, "拉远到中景", 480, 640)
            line = np.asarray(guide)[320, :, 0].astype(int)
            self.assertGreaterEqual(np.diff(line).min(), 0)
            self.assertEqual((line[0], line[-1]), (0, 255))

    def test_pullback_uses_one_original_vision_reference_and_a_separate_target_latent(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "frame.png"
            image = Image.new("RGB", (240, 320), "navy")
            ImageDraw.Draw(image).ellipse((72, 48, 156, 182), fill="orange")
            image.save(original)
            canvas, mask, meta = edit_guides.layout(original, "拉远到中景", 480, 640)
            left, top, right, bottom = meta["placed_reference_xyxy"]
            expected = image.resize((right - left, bottom - top), Image.Resampling.LANCZOS)
            a, b, c, d = meta["undistorted_core_xyxy"]
            self.assertIsNone(
                ImageChops.difference(
                    expected.crop((a - left, b - top, c - left, d - top)), canvas.crop((a, b, c, d))
                ).getbbox()
            )
            self.assertEqual(mask.getpixel((240, 320)), 0)
            self.assertGreater(mask.getpixel((0, 0)), 0)
            g = first_frame_editor.edit_graph("original.png", "widen the view", 1, 480, 640)
            edit_guides.condition(g, "target.png", "mask.png")
            self.assertEqual(g["6"]["inputs"]["images.image_1"], ["5", 0])
            self.assertEqual(g["5"]["inputs"]["image"], "original.png")
            self.assertNotIn("vae", g["6"]["inputs"])
            self.assertEqual(g["11"]["inputs"]["vae"], ["4", 0])
            self.assertEqual(g["8"]["inputs"]["latent_image"], ["14", 0])
            self.assertEqual(g["58"]["inputs"]["images"], ["9", 0])

    def test_anatomical_direction_requires_evidence_of_camera_orientation(self):
        self.assertEqual(edit_guides._target_side("朝向女孩自己的左手", "女孩正面坐在桌后"), 1)
        self.assertEqual(edit_guides._target_side("朝向女孩自己的左手", "女孩背对镜头"), -1)
        self.assertIsNone(edit_guides._target_side("朝向女孩自己的左手", "房间里有一个人"))
        self.assertEqual(edit_guides._target_side("朝向画面左侧", ""), -1)
