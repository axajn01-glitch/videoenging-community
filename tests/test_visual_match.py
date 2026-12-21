"""Known display-frame fixtures, encoded locally with no models or projects."""

import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from videoengine.visual_match import compare


def _check(result, name):
    return next(item["level"] for item in result["checks"] if item["name"] == name)


def _preview(data):
    assert data.startswith("data:image/jpeg;base64,")
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(data.split(",")[1]))))


class ValidateInputs(unittest.TestCase):
    @patch("videoengine.visual_match._frames", side_effect=AssertionError("decoded invalid request"))
    def test_invalid_frames_and_boxes_fail_before_io(self, _):
        good = [0, 0, .5, .5]
        for override in (dict(left_frame=-1), dict(right_frame=False), dict(right_frame=2.0),
                         dict(left_start=4), dict(right_stop=0), dict(left_roi=good),
                         dict(right_roi=good), dict(left_roi=["0", 0, 1, 1], right_roi=good),
                         dict(left_roi=good, right_roi=[0, 0, float("nan"), 1]),
                         dict(left_roi=good, right_roi=[.5, .5, .7, .1]),
                         dict(left_roi=good, right_roi=[0, 0, .5, 0])):
            options = dict(left_frame=3, right_frame=0)
            options.update(override)
            with self.subTest(override=override), self.assertRaises(ValueError):
                compare("a", "b", **options)

    def test_no_path_or_decoder_diagnostic_in_result(self):
        with self.assertRaisesRegex(ValueError, "视频缺失"):
            compare("missing-do-not-print-my-path.mp4", "b", left_frame=0, right_frame=0)


@unittest.skipUnless(shutil.which("ffmpeg"), "local FFmpeg required")
class SourceInspection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.path = Path(temp.name) / "镜头 · 1.mp4"
        texture = np.random.default_rng(82).integers(28, 227, (72, 96, 1), dtype=np.uint8)
        gray = np.repeat(texture, 3, axis=2)
        frames = [np.roll(gray, 2 * k, axis=1) for k in (0, 1, 2, 3, 3, 2, 1, 0)]
        frames.extend(np.full_like(gray, tone) for tone in (0, 0, 255))
        for x, color in [(24, [224, 30, 40]), (60, [224, 30, 40]), (60, [35, 30, 224])]:
            block = np.full_like(gray, 46)
            block[18:54, x:x + 24] = color
            frames.append(block)
        cls.frames = frames
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                        "-s", "96x72", "-r", "16", "-i", "pipe:0", "-c:v", "libx264",
                        "-g", "4", "-bf", "2", "-crf", "8", "-pix_fmt", "yuv444p", str(cls.path)],
                       input=np.array(frames).tobytes(), check=True)
        cls.digest = hashlib.sha256(cls.path.read_bytes()).digest()

    def assess(self, left, right, **kwargs):
        result = compare(self.path, self.path, left_frame=left, right_frame=right, **kwargs)
        json.dumps(result, allow_nan=False)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).digest(), self.digest)
        self.assertEqual(result["metrics"]["frames"], [left, right])
        self.assertTrue(all(v["level"] in ("ok", "review", "unknown") for v in result["checks"]))
        return result

    def test_real_reversal_with_identical_cut_frames(self):
        result = self.assess(3, 4)
        self.assertEqual(result["metrics"]["sample_counts"], [4, 4])
        self.assertEqual(_check(result, "运动方向"), "review")
        self.assertEqual([v["direction"] for v in result["metrics"]["motion"]], ["右", "左"])
        self.assertEqual(_check(result, "构图变化"), "ok")

    def test_selected_texture_is_tracked_outward_from_each_cut_side(self):
        roi = [.25, .25, .5, .5]
        result = self.assess(3, 4, left_roi=roi, right_roi=roi)
        self.assertEqual(_check(result, "选区位移"), "review")
        self.assertEqual([v["direction"] for v in result["metrics"]["region_motion"]], ["右", "左"])
        same = self.assess(3, 0, left_roi=roi, right_roi=roi)
        self.assertEqual(_check(same, "选区位移"), "ok")
        self.assertEqual([v["direction"] for v in same["metrics"]["region_motion"]], ["右", "右"])

    def test_two_local_files_and_one_frame_at_clip_boundary(self):
        other = self.path.with_name("镜头 · 2.mp4")
        shutil.copyfile(self.path, other)
        result = compare(self.path, other, left_frame=0, right_frame=13)
        self.assertEqual(result["metrics"]["sample_counts"], [1, 1])
        self.assertEqual(_check(result, "运动方向"), "unknown")

    def test_trim_bounds_keep_excluded_motion_out(self):
        result = self.assess(3, 4, left_start=3, right_stop=6)
        self.assertEqual(result["metrics"]["sample_counts"], [1, 2])
        self.assertEqual(_check(result, "运动方向"), "unknown")

    def test_black_frames_and_exposure_not_false_match(self):
        dark = self.assess(8, 9)
        self.assertTrue(all(row["level"] == "unknown" for row in dark["checks"]))
        self.assertEqual(_check(self.assess(9, 10), "画面亮度"), "review")

    def test_relocated_object_matches_local_color_not_composition(self):
        result = self.assess(11, 12, left_roi=[.25, .25, .25, .5], right_roi=[.625, .25, .25, .5])
        self.assertEqual(_check(result, "构图变化"), "review")
        self.assertEqual(_check(result, "选区光色"), "ok")
        self.assertEqual(_check(result, "运动方向"), "unknown")

    def test_concentrated_change_below_global_threshold_has_a_location(self):
        result = self.assess(12, 13)
        self.assertEqual(_check(result, "色彩分布"), "ok")
        self.assertEqual(_check(result, "局部色差"), "review")
        spot = result["metrics"]["local_change"]
        self.assertTrue(.625 <= spot["x"] < .875 and .25 <= spot["y"] < .75)
        self.assertAlmostEqual(spot["changed_area_pct"], 12.5, delta=1)

    def test_display_order_and_roi_detect_changed_pixels_at_end_of_stream(self):
        roi = [.625, .25, .25, .5]
        result = self.assess(12, 13, left_roi=roi, right_roi=roi)
        self.assertEqual(result["metrics"]["sample_counts"], [4, 1])
        self.assertEqual(_check(result, "选区光色"), "review")
        self.assertEqual(_check(result, "色彩分布"), "ok")
        for side, n in (("left_image", 12), ("right_image", 13)):
            preview = _preview(result[side]).astype(float)
            self.assertLess(np.mean(np.abs(preview - self.frames[n])), 4)
            self.assertGreater(np.mean(np.abs(preview - self.frames[25 - n])), 10)

    def test_empty_take_bad_frame_and_subpixel_roi(self):
        tiny = [0, 0, .02, .02]
        with self.assertRaisesRegex(ValueError, "太小"):
            self.assess(1, 2, left_roi=tiny, right_roi=tiny)
        for first, last in ((14, 0), (0, 14)):
            with self.assertRaisesRegex(ValueError, "指定的剪接帧"):
                self.assess(first, last)
        bad = self.path.with_name("damaged.mp4")
        bad.write_bytes(b"no frames")
        with self.assertRaisesRegex(ValueError, "无法读取"):
            compare(bad, self.path, left_frame=0, right_frame=1)


if __name__ == "__main__":
    unittest.main()
