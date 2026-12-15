import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from videoengine.prop_match import match_static_prop


class StaticPropTest(unittest.TestCase):
    def test_tracked_replacement_keeps_open_hole_and_occluding_foreground(self):
        background = (95, 142, 154)
        pigment = (28, 45, 230)
        reference = Image.new("RGB", (160, 100), background)
        draw = ImageDraw.Draw(reference)
        draw.rectangle((48, 34, 69, 72), fill=pigment)
        draw.ellipse((64, 39, 88, 63), outline=pigment, width=4)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, target = root / "source.mp4", root / "result.mp4"
            reference.save(root / "reference.png")
            originals = []
            with av.open(str(source), "w") as writer:
                stream = writer.add_stream("libx264rgb", rate=16, options={"crf": "0"})
                stream.width, stream.height, stream.pix_fmt = 160, 100, "rgb24"
                for i in range(5):
                    im = Image.new("RGB", reference.size, background)
                    draw = ImageDraw.Draw(im)
                    x = 48 + i
                    draw.rectangle((x, 34, x + 21, 72), fill=pigment)
                    if i == 4:
                        draw.rectangle((x - 5, 29, x + 32, 77), fill=(204, 151, 139))
                    frame = np.array(im)
                    originals.append(frame)
                    for packet in stream.encode(av.VideoFrame.from_ndarray(frame, format="rgb24")):
                        writer.mux(packet)
                for packet in stream.encode():
                    writer.mux(packet)
            before = source.read_bytes()
            info = match_static_prop(source, root / "reference.png", target, color="蓝色")
            self.assertEqual(info["matched_frames"], 4)
            self.assertTrue(info["tracks"][-1]["occluded"])
            self.assertEqual(before, source.read_bytes())
            with av.open(str(target)) as reader:
                self.assertEqual(reader.streams.video[0].average_rate, Fraction(16))
                frames = [frame.to_ndarray(format="rgb24") for frame in reader.decode(video=0)]
            self.assertEqual(len(frames), 5)
            np.testing.assert_array_equal(frames[-1], originals[-1])
            np.testing.assert_array_equal(frames[1][:20], originals[1][:20])
            for i in range(4):
                _left, top, right, bottom = info["tracks"][i]["target_box"]
                self.assertAlmostEqual(bottom, 73, delta=2)
                self.assertGreater(right, 78 + i)
                self.assertTrue(np.any(frames[i][top:bottom, 74 + i : right, 2] > 180))
                np.testing.assert_array_equal(frames[i][51, 79 + i], background)
