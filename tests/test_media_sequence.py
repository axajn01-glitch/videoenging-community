import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageStat

from videoengine import media


class SequenceMediaTest(unittest.TestCase):
    def test_i2v_uses_only_the_current_action_and_camera(self):
        shot = {"sequence_length": 4, "duration_seconds": 5, "camera": "固定机位",
                "motion_prompt": "白衣女子低头。低头静候。场景外观。",
                "confirmed_shot": "中景：女子低头，抬头转向门口。",
                "references": {"character": "黑发女子"}, "reference_roles": ["character"],
                "visual_prompt": "前一次镜头的构图", "i2v_opening_direction": "Her chin is lowered.",
                "i2v_motion_prompt": "She raises her chin and turns her head toward screen right.",
                "motion_beats": ["抬起。", "放回。"],
                "i2v_beat_prompts": ["She grips and lifts the handle.", "She lowers the object and releases her grip."]}
        def prompt(index=None):
            return media._graph(shot, "video", 42, beat_index=index)["6"]["inputs"]["text"]
        self.assertEqual(prompt(), shot["i2v_motion_prompt"] + " Locked-off camera.")
        self.assertEqual(prompt(0), shot["i2v_beat_prompts"][0] + " Locked-off camera.")
        self.assertEqual(prompt(1), shot["i2v_beat_prompts"][1] + " Locked-off camera.")
        opening = media._graph(shot, "reference", 42)["6"]["inputs"]["text"]
        self.assertEqual(opening, "黑发女子。Her chin is lowered.")
        del shot["i2v_motion_prompt"]
        self.assertIn("女子抬头转向门口", prompt())
        self.assertNotIn("低头", prompt())
        self.assertNotIn("场景外观", prompt())

    def test_wide_opening_leaves_room_for_the_actor_to_walk(self):
        for framing in ("固定全景", "wide shot, fixed camera"):
            shot = {"sequence_length": 4, "framing": framing, "reference_roles": ["character"],
                    "visual_prompt": "演员坐在院子里。"}
            graph = media._graph(shot, "reference", 2)
            self.assertIn("全身从头到脚", graph["6"]["inputs"]["text"])
            self.assertIn("脸部特写", graph["7"]["inputs"]["text"])

    def test_four_shot_video_has_real_frames_for_cut_and_handles(self):
        shot = {"sequence_length": 4, "sequence_index": 2, "motion_prompt": "一朵花舒展。",
                "duration_seconds": 5, "aspect_ratio": "竖屏"}
        graph = media._graph(shot, "video", 42)
        self.assertEqual(graph["55"]["inputs"]["length"], 85)
        self.assertEqual(graph["57"]["inputs"]["fps"], 16)
        self.assertEqual(graph["55"]["inputs"]["start_image"], ["56", 0])
        self.assertEqual(graph["6"]["inputs"]["text"], shot["motion_prompt"])
        self.assertNotIn("主体消失", graph["7"]["inputs"]["text"])
        legacy = media._graph({"prompt": "一朵花舒展。"}, "video", 42)
        self.assertIn("主体消失", legacy["7"]["inputs"]["text"])
        for duration in (1, 2.6, 5.4, 8):
            frames, fps = media._source_format(dict(shot, duration_seconds=duration))
            self.assertGreaterEqual(frames / fps, duration + 0.25)
            self.assertEqual(frames % 4, 1)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_derived_frame_uses_previous_pose_shot_prompt_and_pinned_references(self):
        # The existing local benchmark supplies a real source clip with movement.
        previous = media.ROOT / "benchmark/step3/20261126-release/shot.mp4"
        anchor = previous.with_name("reference.png")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "next"
            dest.mkdir()
            prior = Path(tmp) / "prior"
            prior.mkdir()
            previous = Path(shutil.copy(previous, prior))
            anchor = Path(shutil.copy(anchor, prior))
            prior_receipt = {"request": {"shot": {"framing": "固定全景"}},
                             "video": {"file": previous.name, "sha256": media._sha(previous)},
                             "first_frame": {"file": anchor.name, "sha256": media._sha(anchor)}}
            (prior / "receipt.json").write_text(json.dumps(prior_receipt), encoding="utf-8")
            shot = {"sequence_length": 4, "sequence_index": 2, "visual_prompt": "猫向窗外侧身。",
                    "reference_roles": ["character", "style"], "references": {"character": "白猫", "style": "自然光"},
                    "start_state": "猫坐着", "end_state": "猫站起", "framing": "中景"}
            receipt = {"seed": 7, "request": {"previous_sha256": media._sha(previous)}}
            # Confirm the exact composition guide reaches the image-to-image graph and
            # that an immutable receipt re-opens without submitting another job.
            api = Mock()
            uploaded = {}

            def upload(data, name, mime):
                uploaded[name] = data
                return name

            def readback(route, timeout):
                if "type=input" in route:
                    filename = media.parse.parse_qs(media.parse.urlsplit(route).query)["filename"][0]
                    return io.BytesIO(uploaded[filename])
                return io.BytesIO(anchor.read_bytes())

            api.upload.side_effect = upload
            api.open.side_effect = readback
            with patch.object(media, "_job", return_value={"filename": "generated.png", "type": "output"}) as job:
                ref, frame, meta, transform = media._sequence_frame(
                    api, shot, dest, anchor, previous, receipt, lambda _: None)
                self.assertEqual(meta["sha256"], media._sha(anchor))
                self.assertNotEqual(frame, ref)
                graph = job.call_args.args[1]
                self.assertEqual(graph["55"]["class_type"], "VAEEncode")
                self.assertEqual(graph["6"]["inputs"]["text"], shot["visual_prompt"])
                self.assertEqual(graph["56"]["inputs"]["image"], next(iter(uploaded)))
                details = receipt["continuity"]
                self.assertEqual(details["previous_end"]["frame_index"], 64)
                self.assertEqual(details["guide"]["base_sha256"], details["previous_end"]["sha256"])
                self.assertEqual(details["guide"]["sha256"], media._sha(dest / "composition-guide.png"))
                self.assertEqual(details["guide"]["base_framing"], "固定全景")
                self.assertEqual(details["guide"]["zoom"], 1.45)
                self.assertEqual(details["guide"]["crop_box"], [74, 99, 406, 541])
                self.assertEqual(details["reference_roles"], shot["references"])
                receipt.update(reference=meta, first_frame={"file": frame.name, "sha256": media._sha(frame),
                                                          "transform": transform})
                saved = json.loads(json.dumps(receipt))
                self.assertEqual(media._sequence_frame(None, shot, dest, anchor, previous, saved, None)[:2],
                                 (ref, frame))
                self.assertEqual(job.call_count, 1)
                with Image.open(dest / "previous-last-frame.png") as im:
                    self.assertEqual(im.size, (480, 640))
                prior_receipt["request"]["shot"]["framing"] = "固定中景"
                (prior / "receipt.json").write_text(json.dumps(prior_receipt), encoding="utf-8")
                again = Path(tmp) / "unchanged-size"
                again.mkdir()
                new_receipt = {"seed": 9, "request": receipt["request"]}
                media._sequence_frame(api, shot, again, anchor, previous, new_receipt, lambda _: None)
                self.assertEqual(new_receipt["continuity"]["guide"]["zoom"], 1)
                self.assertEqual(new_receipt["continuity"]["guide"]["crop_box"], [0, 0, 480, 640])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_two_beats_bind_actual_last_frame_and_rejoin_through_real_ffmpeg(self):
        source = media.ROOT / "benchmark/step3/20261126-release/shot.mp4"
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            # Feed two measured excerpts of the actual benchmark into the download
            # boundary. The seam, frame extraction and final encode all run normally.
            fixtures = []
            for phase, start, end in ((1, 0, 33), (2, 32, 61)):
                path = dest / f"fixture-{phase}.mp4"
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-vf",
                                f"trim=start_frame={start}:end_frame={end},setpts=N/(16*TB)",
                                "-r", "16", "-c:v", "libx264", "-an", str(path)], check=True)
                fixtures.append(path)
            initial = dest / "opening.png"
            media._extract_frame(source, 0, initial)
            shot = {"sequence_length": 4, "sequence_index": 3, "motion_beats": ["抬起。", "放回。"],
                    "duration_seconds": 3.5, "references": {}}
            receipt = {"seed": 3, "first_frame": {"file": initial.name},
                       "video_input": {"sha256": media._sha(initial), "load_image": "initial.png"}}
            api = Mock()
            blobs = []
            api.upload.side_effect = lambda content, name, mime: blobs.append(content) or name
            api.open.side_effect = lambda *args, **kw: io.BytesIO(blobs[-1])
            with patch.object(media, "_job", side_effect=fixtures) as jobs, patch.object(
                    media, "save_video", side_effect=lambda _, output, target: shutil.copyfile(output, target)):
                media._render_beats(api, shot, dest, receipt, lambda _: None)
                first_graph, second_graph = [call.args[1] for call in jobs.call_args_list]
                self.assertIn("抬起", first_graph["6"]["inputs"]["text"])
                self.assertNotIn("放回", first_graph["6"]["inputs"]["text"])
                self.assertIn("放回", second_graph["6"]["inputs"]["text"])
                self.assertEqual(receipt["join"]["source_frames"], [33, 29])
                self.assertEqual(receipt["join"]["output_frames"], 61)
                self.assertEqual(blobs[0], (dest / "motion-01-end.png").read_bytes())
                self.assertEqual(receipt["join"]["handoff_sha256"], media._sha(dest / "motion-01-end.png"))
                for combined_idx, path, source_idx in ((0, fixtures[0], 0), (32, fixtures[0], 32),
                                                       (33, fixtures[1], 1), (60, fixtures[1], 28)):
                    media._extract_frame(dest / "shot.mp4", combined_idx, dest / "actual.png")
                    media._extract_frame(path, source_idx, dest / "expected.png")
                    with Image.open(dest / "actual.png") as actual, Image.open(dest / "expected.png") as expected:
                        diff = ImageStat.Stat(ImageChops.difference(actual, expected))
                        self.assertLess(max(diff.mean), 3.0)
                # Local completed segments survive recomposition without resubmission.
                media._render_beats(api, shot, dest, receipt, lambda _: None)
                self.assertEqual(jobs.call_count, 2)
