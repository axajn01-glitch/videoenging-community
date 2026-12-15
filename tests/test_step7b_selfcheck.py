"""Unit tests for the 07-B self-check. No models, CUDA context, or disk fixtures."""

from contextlib import ExitStack, nullcontext, redirect_stdout
from copy import deepcopy
import io
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from installer import selfcheck as check


class Step7bSelfcheck(unittest.TestCase):
    def test_ball_stays_in_frame(self):
        for spec in (check.STANDARD, *check.COMPAT_SPECS):
            with self.subTest(spec=spec), io.BytesIO() as output:
                check.reference(output, spec)
                with Image.open(output) as image:
                    self.assertEqual(image.size, spec[:2])
                    r, g, b = image.getpixel((round(127*spec[0]/480), round(401*spec[1]/640)))
                    self.assertGreater(r, max(g, b) + 80)

    def test_clip_requires_declared_size_frame_count_and_motion(self):
        for spec in (check.STANDARD, *check.COMPAT_SPECS):
            w, h, count = spec
            info = {"width": w, "height": h, "codec_name": "h264", "nb_frames": str(count)}
            with self.subTest(spec=spec), patch.object(check, "probe_video", return_value=info), \
                    patch.object(check.subprocess, "run") as ffmpeg:
                frame = b"0, 0, abc\n"
                ffmpeg.return_value.stdout = frame * (count-1) + b"0, 0, def\n"
                self.assertEqual(check.verify_clip("clip.mp4", spec)["decoded_frames"], count)
                for raw in (frame * count, frame * (count-2) + b"0, 0, def\n"):
                    ffmpeg.return_value.stdout = raw
                    with self.assertRaises(ValueError):
                        check.verify_clip("clip.mp4", spec)
                info["width"] += 32
                with self.assertRaisesRegex(ValueError, "画幅"):
                    check.verify_clip("clip.mp4", spec)

    def fixture(self, outcomes, compat=True, wrong_torch=False):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        enter(redirect_stdout(io.StringIO()))
        profile = "compat6-cu128" if compat else "standard-cu130"
        enter(patch.dict(os.environ, {"VIDEOENGINE_PROFILE": profile}))
        os.environ.pop("VIDEOENGINE_COMFY_FILES", None)
        self.root = Path("unit-tests-only")
        self.records = {}
        self.events = []
        self.worker = Mock()
        self.worker.wait.side_effect = lambda timeout: self.events.append("exited")
        self.api = Mock(children={"id": self.worker})
        def start():
            self.events.append("start")
            self.assertEqual(bool(os.environ.get("VIDEOENGINE_COMFY_FILES")), compat)
            return self.api, {"backend": "H3", "pytorch": "2.10.0+cu130" if wrong_torch or not compat
                              else "2.10.0+cu128"}

        def save(path, data):
            self.records[path] = deepcopy(data)

        enter(patch.object(check, "owner_lock", return_value=nullcontext()))
        enter(patch.object(Path, "mkdir"))
        enter(patch.object(Path, "read_bytes", return_value=b'{"prompt_id":"id"}'))
        self.publish = enter(patch.object(Path, "replace"))
        enter(patch.object(check.shutil, "copyfile"))
        enter(patch.object(check, "write_json", side_effect=save))
        enter(patch.object(check, "snapshot", return_value={
            "system_ram": {"used_mib": 9000}, "gpus": [{"index": 0, "used_mib": 4123, "free_mib": 2000}]}))
        enter(patch.object(check, "reference"))
        enter(patch.object(check.h3, "start_service", side_effect=start))
        enter(patch.object(check.media, "_upload_image", return_value={"load_image": "ball.png", "sha256": "sha"}))
        self.graph = enter(patch.object(check.h3, "graph", return_value={}))
        self.render = enter(patch.object(check.media, "_job", side_effect=outcomes))
        enter(patch.object(check.media, "_release_models", side_effect=lambda api: self.events.append("release")))
        enter(patch.object(check, "save_video"))
        enter(patch.object(check, "verify_clip", return_value={"decoded_frames": 22}))
        enter(patch.object(check, "digest", return_value="sha"))

    @property
    def receipt(self):
        return self.records[self.root / "verified.json"]

    def test_oom_releases_before_single_smaller_retry(self):
        self.fixture([RuntimeError("CUDA out of memory."), {}])
        check.run(self.root)
        self.assertEqual(self.events, ["start", "exited", "release", "start", "release"])
        self.assertNotIn("VIDEOENGINE_COMFY_FILES", os.environ)
        self.assertEqual([c.args[-3:] for c in self.graph.call_args_list], [(384, 512, 22), (288, 384, 22)])
        self.assertEqual(self.receipt["state"], "passed")
        self.assertEqual(self.receipt["pytorch"], "2.10.0+cu128")
        self.assertEqual(self.receipt["metrics"]["peak_system_ram_used_mib"], 9000)
        self.assertEqual(self.receipt["metrics"]["gpu_observations"]["0"]["max_used_mib"], 4123)
        attempts = self.receipt["attempts"]
        self.assertEqual([a["state"] for a in attempts], ["failed", "passed"])
        self.assertNotEqual(attempts[0]["run"], attempts[1]["run"])
        self.assertIn("CUDA out of memory", self.records[
            self.root / "runs" / attempts[0]["run"] / "result.json"]["error"])
        self.publish.assert_called_once()

    def test_no_third_attempt(self):
        self.fixture([RuntimeError("You ran out of memory on your GPU")] * 2)
        with self.assertRaisesRegex(RuntimeError, "GPU"):
            check.run(self.root)
        self.assertEqual(self.render.call_count, 2)
        self.assertEqual(self.receipt["state"], "failed")
        self.publish.assert_not_called()

    def test_no_retry_if_worker_has_not_exited(self):
        self.fixture([RuntimeError("CUDA error: out of memory")])
        self.worker.wait.side_effect = subprocess.TimeoutExpired("worker", 60)
        with self.assertRaisesRegex(RuntimeError, "尚未退出"):
            check.run(self.root)
        self.assertEqual(self.render.call_count, 1)
        self.publish.assert_not_called()

    def test_standard_oom_is_not_retried(self):
        self.fixture([RuntimeError("CUDA out of memory")], compat=False)
        with self.assertRaisesRegex(RuntimeError, "CUDA"):
            check.run(self.root)
        self.assertEqual(self.graph.call_args.args[-3:], (480, 640, 39))
        self.assertEqual(self.render.call_count, 1)

    def test_driver_error_is_not_retried(self):
        self.fixture([RuntimeError("CUDA driver version is insufficient")])
        with self.assertRaisesRegex(RuntimeError, "driver"):
            check.run(self.root)
        self.assertEqual(self.render.call_count, 1)
        self.assertFalse(check._gpu_oom("DefaultCPUAllocator: out of memory"))

    def test_wrong_runtime_fails_before_render(self):
        self.fixture([], wrong_torch=True)
        with self.assertRaisesRegex(RuntimeError, "PyTorch"):
            check.run(self.root)
        self.render.assert_not_called()
        self.publish.assert_not_called()
        self.assertEqual(self.receipt["state"], "failed")


if __name__ == "__main__":
    unittest.main()
