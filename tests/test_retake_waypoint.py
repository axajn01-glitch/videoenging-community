import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np
from PIL import Image
from scipy.spatial import ConvexHull

from videoengine import retake


class HandleGuideTests(unittest.TestCase):
    def test_unresolved_hover_pose_does_not_modify_neighboring_frames(self):
        # The selected hover has no visible hand. Neighbouring frames do contain
        # separable foreground, so a partially applied correction would change them.
        background = np.full((96, 128, 3), 51, dtype=np.uint8)
        cup = np.zeros(background.shape[:2], dtype=bool)
        cup[40:75, 72:94] = True
        cup[43:64, 94:106] = True
        cup[46:61, 96:103] = False
        background[cup] = [180, 14, 17]
        prior = []
        for i in range(14):
            frame = background.copy()
            if i not in (0, 4):
                frame[47:63, 45 : 69 if i < 7 else 75] = [230, 183, 143]
            prior.append(Image.fromarray(frame))
        original = [image.tobytes() for image in prior]
        with (
            patch.object(retake, "_shape", return_value=(cup, (72, 40, 106, 75), (82, 75), cup)),
            patch.object(retake, "ConvexHull", wraps=ConvexHull) as hull,
        ):
            waypoint = retake._handle_waypoint(prior, 4, "red", 12)
        self.assertIsNone(waypoint)
        self.assertGreater(hull.call_count, 0)
        self.assertEqual(original, [image.tobytes() for image in prior])

    def test_low_contrast_has_no_handle_correction(self):
        prior = [Image.new("RGB", (96, 96), (35, 32, 30)) for _ in range(18)]
        self.assertIsNone(retake._handle_waypoint(prior, 5, "red", 16))

    def test_only_explicit_precontact_pause_activates_timing_guide(self):
        self.assertTrue(retake.before_contact_pause("她的手在碰到杯柄前停一下，再拿起来。"))
        self.assertFalse(retake.before_contact_pause("她用左手拿起杯子，喝完以后停顿。"))

    def test_pause_slows_hand_but_keeps_rest_of_frame_advancing(self):
        # Top stripe changes continuously; a bright foreground patch reaches a stationary red block below it.
        with tempfile.TemporaryDirectory() as tmp:
            original, guide = (Path(tmp) / name for name in ("original.mp4", "guide.mp4"))
            with av.open(str(original), "w") as writer:
                stream = writer.add_stream("libx264rgb", rate=16)
                stream.width, stream.height, stream.pix_fmt = 192, 160, "rgb24"
                stream.options = {"crf": "0", "preset": "ultrafast"}
                for index in range(81):
                    rgb = np.full((160, 192, 3), 40, dtype=np.uint8)
                    rgb[:28] = 30 + 2 * index
                    rgb[88:130, 118:152] = [196, 28, 24]
                    hand = min(118, 62 + 2 * index)
                    rgb[96:119, hand - 16 : hand] = [220, 176, 144]
                    for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
                        writer.mux(packet)
                for packet in stream.encode():
                    writer.mux(packet)
            info = retake.prepare_guide(
                original, guide, {"references": {"prop": "红色方块"}}, 85, 16, False
            )
            a, b = info["guided_pause_frames"]
            live = info["live_plate"]
            self.assertTrue(live["localized"])
            self.assertLess(
                live["hand_source_range_during_pause"][1] - live["hand_source_range_during_pause"][0], 1
            )
            with av.open(str(guide)) as reader:
                decoded = [f.to_ndarray(format="rgb24").astype(float) for f in reader.decode(video=0)]
            self.assertEqual(len(decoded), 85)
            self.assertGreater((decoded[b][:20] - decoded[a][:20]).mean(), 15)
            self.assertLess(np.abs(decoded[b][94:122, 90:153] - decoded[a][94:122, 90:153]).mean(), 12)
