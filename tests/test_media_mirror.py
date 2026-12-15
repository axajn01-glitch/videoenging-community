import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageOps, ImageStat

from videoengine import media


class MirrorPickupTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_return_take_reuses_confirmed_first_beat_and_its_pinned_opening(self):
        donor = media.ROOT / "benchmark/step4/pickup/shots/03"
        original = json.loads((donor / "receipt.json").read_text(encoding="utf8"))
        first = original["motion_parts"]["motion-01"]
        shot = dict(original["request"]["shot"], return_to_opening=True)
        with tempfile.TemporaryDirectory() as t:
            dest = Path(t)
            api, uploads = Mock(), []
            api.upload.side_effect = lambda data, name, mime: uploads.append(data) or name
            api.open.side_effect = lambda *a, **k: io.BytesIO(uploads[-1])
            with patch.object(media, "_start_service", return_value=(api, {})), patch.object(
                    media, "_job", return_value=donor / "motion-02.mp4") as job, patch.object(
                    media, "save_video", side_effect=lambda _, s, out: shutil.copyfile(s, out)):
                files = media.render(shot, dest, reuse_first_beat_from=donor)
                self.assertEqual(media.render(shot, dest, reuse_first_beat_from=donor), files)
            job.assert_called_once()
            _, graph, _, stage, _, _ = job.call_args.args
            self.assertEqual(stage, "motion-02")
            info = json.loads((dest / files["receipt"]).read_text(encoding="utf8"))
            self.assertEqual(info["video"]["jobs"], ["motion-02-job.json"])
            actual_id = json.loads((donor / first["job"]).read_text())["prompt_id"]
            self.assertEqual(info["video"]["reused_prompt_ids"], [actual_id])
            self.assertEqual(media._sha(dest / "motion-01.mp4"), first["sha256"])
            self.assertEqual(media._sha(dest / files["first_frame"]), original["first_frame"]["sha256"])
            self.assertEqual(info["motion_parts"]["motion-02"]["end_target"]["sha256"], original["first_frame"]["sha256"])
            self.assertEqual(graph["86"]["inputs"]["image"], info["video_input"]["load_image"])
            self.assertEqual(graph["56"]["inputs"]["image"], info["motion_parts"]["motion-02"]["input"]["load_image"])
            media._extract_frame(donor / first["file"], first["frames"] - 1, dest / "expected.png")
            self.assertEqual(media._sha(dest / "expected.png"), info["join"]["handoff_sha256"])

    def test_swaps_sides_only_in_model_video_directions(self):
        self.assertEqual(media._mirror_directions("Screen-right, Left hand. LEFTWARD, leftmost, upright. 左右手，左转、向右。"),
                         "Screen-left, Right hand. RIGHTWARD, rightmost, upright. 左右手，右转、向左。")
        self.assertEqual(media._mirror_directions("The cup is left on the table."), "The cup is left on the table.")
        shot = {"mirror_handedness": True, "sequence_length": 2, "duration_seconds": 5, "visual_prompt":"右手在桌下",
                "i2v_motion_prompt":"Left hand takes the cup at screen-right.", "negative_prompt":"right hand"}
        self.assertEqual(media._graph(shot, "reference", 2)["6"]["inputs"]["text"], "右手在桌下")
        video = media._graph(shot, "video", 2)
        self.assertEqual(video["6"]["inputs"]["text"], "Right hand takes the cup at screen-left.")
        self.assertIn("left hand", video["7"]["inputs"]["text"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_model_and_display_orientations_survive_resume(self):
        base = media.ROOT / "benchmark/step4/release/shots/02"
        previous = base / "shot.mp4"
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder)
            fixture = []
            for label, begin, end in (("grip", 0, 45), ("release", 44, 85)):
                file = dest / (label + ".mp4")
                subprocess.run(["ffmpeg", "-v", "error", "-i", str(previous), "-vf",
                                f"trim=start_frame={begin}:end_frame={end},setpts=PTS-STARTPTS,hflip",
                                "-fps_mode", "passthrough", "-an", str(file)], check=True)
                fixture.append(file)
            api, uploads = Mock(), {}
            def upload(data, name, mime):
                uploads[name] = data
                return name
            def read(route, timeout):
                query = media.parse.parse_qs(media.parse.urlsplit(route).query)
                return io.BytesIO(uploads[query["filename"][0]])
            api.upload.side_effect, api.open.side_effect = upload, read
            shot = {"mirror_handedness": True, "return_to_opening": True, "sequence_length":4, "sequence_index":3,
                    "framing":"固定中景", "duration_seconds":5, "motion_beats":["左手提杯","放回松手"],
                    "i2v_beat_prompts":["Her left hand lifts the cup.", "Her left hand lowers the cup."]}
            anchor = base / "opening.png"
            with patch.object(media, "_start_service", return_value=(api, {})) as service, patch.object(
                    media, "_job", side_effect=fixture) as job, patch.object(
                    media, "save_video", side_effect=lambda _, path, target: shutil.copyfile(path, target)):
                files = media.render(shot, dest, anchor, previous_video=previous)
                receipt = json.loads((dest / files["receipt"]).read_text(encoding="utf8"))
                first_model = dest / files["model_first_frame"]
                first_display = dest / files["first_frame"]
                with Image.open(first_display) as display, Image.open(first_model) as model:
                    self.assertIsNone(ImageChops.difference(ImageOps.mirror(display.convert("RGB")), model).getbbox())
                self.assertNotEqual(receipt["first_frame"]["sha256"], receipt["video_input"]["sha256"])
                self.assertEqual(receipt["video_input"]["sha256"], media._sha(first_model))
                self.assertEqual(uploads[receipt["video_input"]["load_image"]], first_model.read_bytes())
                self.assertEqual(receipt["continuity"]["previous_end"]["frame_index"], 84)
                self.assertEqual(receipt["continuity"]["previous_end"]["sha256"], media._sha(first_display))
                self.assertTrue(all("right hand" in call.args[1]["6"]["inputs"]["text"] for call in job.call_args_list))
                first_graph, second_graph = [call.args[1] for call in job.call_args_list]
                self.assertNotIn("86", first_graph)
                self.assertEqual(second_graph["86"]["inputs"]["image"], receipt["video_input"]["load_image"])
                self.assertEqual(second_graph["56"]["inputs"]["image"], receipt["motion_parts"]["motion-02"]["input"]["load_image"])
                self.assertEqual(second_graph["90"]["inputs"]["batch_size"], 9)
                self.assertEqual(second_graph["3"]["inputs"]["latent_image"], ["94", 0])
                target = receipt["motion_parts"]["motion-02"]["end_target"]
                self.assertEqual(target["sha256"], media._sha(first_model))
                self.assertEqual(target["display_sha256"], media._sha(first_display))
                for stage in ("motion-01", "motion-02"):
                    bound = receipt["motion_parts"][stage]["input"]
                    self.assertEqual(uploads[bound["load_image"]], (dest / bound["file"]).read_bytes())
                self.assertEqual(receipt["video"]["transform"], "hflip")
                self.assertEqual(receipt["video"]["stream"]["nb_frames"], "85")
                media._extract_frame(dest / "model-shot.mp4", 60, dest / "model-60.png")
                media._extract_frame(dest / "shot.mp4", 60, dest / "display-60.png")
                with Image.open(dest / "model-60.png") as model, Image.open(dest / "display-60.png") as display:
                    diff = ImageChops.difference(ImageOps.mirror(model), display)
                    self.assertLess(max(ImageStat.Stat(diff).mean), 3)
                self.assertEqual(media.render(shot, dest, anchor, previous_video=previous), files)
                self.assertEqual(service.call_count, 1)
                self.assertEqual(job.call_count, 2)
