"""Regressions isolated by the 8 GB release's cut and retake receipts."""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import unittest
from unittest.mock import patch

import av
import numpy as np
from PIL import Image

from videoengine import editing, h3, media, retake


class CueAndPoseTests(unittest.TestCase):
    def test_temporal_guidance_uses_take_even_without_adjacent_end_image(self):
        shot = {"selected_frame": {"version": 1}}
        with patch.object(media, "_h3_continuous_control") as continuous, \
                patch.object(media, "_h3_retake_control") as sparse:
            media._directed_h3_controls(None, {}, shot, "donor", None, None, {}, False, 141, 120, None, None)
            continuous.assert_called_once()
            sparse.assert_not_called()
            receipt = {"timing_guide": {"native_h3_anchors": [{"frame": 15}]}}
            media._directed_h3_controls(None, {}, shot, "donor", None, None, receipt, False, 141, 120, None, None)
            self.assertEqual(continuous.call_count, 1)
            sparse.assert_called_once()

    def test_cue_holds_actual_opening_then_settles_into_confirmed_reaction(self):
        for seconds in (0.5, 1.5):
            flow = h3.graph("looks up at a sound", "selected.png", 4, 480, 640, 141)
            times = h3.condition_settled_pose(flow, "matching-turned-head.png", 120, "reaction",
                                              reaction_cue=seconds)
            self.assertEqual(flow["74"]["inputs"]["frame_idx"], round(seconds * 24))
            self.assertEqual(flow["74"]["inputs"]["image"], flow["8"]["inputs"]["first_frame"])
            self.assertEqual(flow["71"]["inputs"]["positive"], ["74", 0])
            self.assertEqual(flow["71"]["inputs"]["image"], flow["8"]["inputs"]["last_frame"])
            self.assertLessEqual(times[0] - round(seconds * 24), 24)

    def test_face_tracker_chooses_the_return_turn_when_opening_is_a_profile(self):
        # A figure goes from profile to frontal, waits, then turns back towards
        # the sound. The face detector only resolves the frontal interval.
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"turn.mp4"
            with av.open(str(path), "w") as video:
                stream = video.add_stream("libx264rgb", rate=16)
                stream.width, stream.height, stream.pix_fmt = 160, 160, "rgb24"
                stream.options = {"crf": "0", "preset": "ultrafast"}
                for i in range(80):
                    position = np.interp(i, [0, 10, 25, 43, 55, 79], [0, 0, 1, 1, 0, 0])
                    frame = np.zeros((160, 160, 3), np.uint8)
                    frame[55:74, 55:72] = round(150 * position)
                    frame[55:74, 72:88] = round(150 * (1 - position))
                    for packet in stream.encode(av.VideoFrame.from_ndarray(frame, format="rgb24")):
                        video.mux(packet)
                for packet in stream.encode():
                    video.mux(packet)
            def frontal(gray):
                return (50, 48, 90, 78) if gray[63, 60] > 110 else None
            with patch.object(editing, "_eye_region", side_effect=frontal):
                reaction = editing._face_reaction(path, 0, 80, 16)
            self.assertEqual(reaction["event"], "turn_towards_settled_pose")
            self.assertTrue(41 <= reaction["frame"] <= 48, reaction)

    def test_clear_handle_pause_observes_motion_outside_the_rim(self):
        frames = []
        for i in range(28):
            frame = np.full((160, 160, 3), [60, 55, 50], np.uint8)
            frame[65:109, 54:82] = [194, 35, 38]
            frame[72:98, 82:103] = [194, 35, 38]
            frame[76:94, 82:98] = [60, 55, 50]
            x = max(91, 146 - 2*i)
            frame[80:93, x:x+17] = [190, 174, 160]
            frames.append(Image.fromarray(frame))
        index, measure = retake._clear_reach(frames, 25, "red", 16)
        self.assertIsNotNone(measure)
        self.assertLess(index, 25)
        self.assertGreaterEqual(measure["rim_to_motion_px"], 2)

    def test_a_hand_resting_near_the_rim_is_not_a_completed_reach(self):
        rest = np.full((160,160,3), (58,52,48), np.uint8)
        rest[65:109,54:82] = [194,35,38]
        rest[72:98,82:103] = [194,35,38]
        rest[76:94,82:98] = [58,52,48]
        frames = []
        positions = [(99,100),(99,100),(99,99),(99,99),(99,98),(98,95),(97,92),
                     (97,88),(97,85),(93,81),(88,80),(86,80),(84,80),(84,80),(84,80)]
        for x,y in positions:
            frame = rest.copy()
            frame[y:y+13,x:x+24] = [206,157,126]
            frames.append(Image.fromarray(frame))
        index, info, offset = retake._approached_handle(frames,2,"red",16,14)
        self.assertGreaterEqual(index,6)
        self.assertGreater(info["reach_change_from_rest"],6)
        self.assertGreaterEqual(info["reach_change_from_rest"],.45*info["grasp_change_from_rest"])
        self.assertIsNone(offset)
        self.assertEqual(info["original_rgb_sha256"], hashlib.sha256(frames[index].tobytes()).hexdigest())

    def test_native_guide_requires_both_hashes_and_converts_the_edit_interval(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            timeline, native = root/"shot.mp4", root/"h3-native.mp4"
            for file, fps in ((timeline, 16), (native, 24)):
                with av.open(str(file), "w") as writer:
                    stream = writer.add_stream("libx264rgb", rate=fps)
                    stream.width, stream.height, stream.pix_fmt = 32, 32, "rgb24"
                    for i in range(fps):
                        pixels=np.full((32,32,3), i, np.uint8)
                        for packet in stream.encode(av.VideoFrame.from_ndarray(pixels, format="rgb24")):
                            writer.mux(packet)
                    for packet in stream.encode():
                        writer.mux(packet)
            record={"video_backend":"h3","video":{"file":timeline.name,
                    "sha256":hashlib.sha256(timeline.read_bytes()).hexdigest()}}
            receipt=root/"receipt.json"
            receipt.write_text(json.dumps(record),encoding="utf8")
            self.assertEqual(retake._timing_donor(timeline,[3,11]),(timeline,3,11,16.,16,True,False))
            record["video"].update(native_file=native.name,native_sha256=hashlib.sha256(native.read_bytes()).hexdigest())
            receipt.write_text(json.dumps(record),encoding="utf8")
            self.assertEqual(retake._timing_donor(timeline,[3,11]),(native,5,17,24.,24,True,True))
            for field in ("sha256","native_sha256"):
                bad={**record,"video":{**record["video"],field:"0"*64}}
                receipt.write_text(json.dumps(bad),encoding="utf8")
                with self.assertRaisesRegex(ValueError,"首剪回执"):
                    retake._timing_donor(timeline,[3,11])


if __name__ == "__main__":
    unittest.main()
