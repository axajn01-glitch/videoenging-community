"""Verify video sizes using workflow descriptions and metadata only."""

import os
import unittest
from unittest.mock import patch

from videoengine import compat07, editing, h3, media


class OutputResolutionTests(unittest.TestCase):
    def test_ordinary_video_starts_at_480p_in_both_profiles(self):
        for profile in ("", compat07.COMPAT):
            for count in (1, 4):
                for aspect, size in ((None, (480, 640)), ("竖屏", (480, 640)), ("横屏", (640, 480))):
                    with self.subTest(profile=profile, count=count, aspect=aspect), \
                            patch.dict(os.environ, VIDEOENGINE_PROFILE=profile):
                        shot = {"video_model": "h3", "sequence_length": count}
                        if aspect:
                            shot["aspect_ratio"] = aspect
                        self.assertEqual(media._dimensions(shot), size)
                        flow = h3.graph("test", "ref.png", 123, *media._dimensions(shot), 124)
                        inputs = flow["8"]["inputs"]
                        self.assertEqual((inputs["width"], inputs["height"]), size)

    @patch.dict(os.environ, VIDEOENGINE_PROFILE=compat07.COMPAT)
    def test_explicit_compat_trial_preserves_its_own_size_and_length(self):
        for width, height, frames in compat07.COMPAT_SPECS:
            shot = {"video_model": "h3", "compat_trial": [width, height, frames]}
            self.assertEqual(media._dimensions(shot), (width, height))
            self.assertEqual(media._single_h3_frames(shot), 22)
            shot["aspect_ratio"] = "横屏"
            self.assertEqual(media._dimensions(shot), (height, width))

    def test_trial_cannot_override_main_profile_or_sequence(self):
        for profile, count in (("", 1), (compat07.COMPAT, 2)):
            shot = {"video_model": "h3", "compat_trial": [384, 512, 22], "sequence_length": count}
            with patch.dict(os.environ, VIDEOENGINE_PROFILE=profile), self.assertRaises(ValueError):
                media._dimensions(shot)

    def test_export_preserves_native_size_including_older_projects(self):
        for width, height in ((480, 640), (640, 480), (384, 512), (720, 1280)):
            track = {"size": [width, height], "in_frame": 2, "out_frame_exclusive": 12}
            stream = {"width": width, "height": height, "nb_frames": "20"}
            self.assertEqual(editing._verify_output(stream, [track, track]), 20)

    def test_export_rejects_missing_or_changed_dimensions_and_wrong_length(self):
        track = {"size": [480, 640], "in_frame": 2, "out_frame_exclusive": 12}
        for width, height in ((640, 480), (384, 512), (720, 1280), (None, 640)):
            with self.assertRaisesRegex(RuntimeError, "分辨率"):
                editing._verify_output({"width": width, "height": height, "nb_frames": "10"}, [track])
        with self.assertRaisesRegex(RuntimeError, "画格数"):
            editing._verify_output({"width": 480, "height": 640, "nb_frames": "9"}, [track])
