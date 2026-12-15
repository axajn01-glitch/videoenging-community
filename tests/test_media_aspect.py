import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from videoengine.media import _graph, _sha, _snapshot_reference, prepare_reference


class MediaAspectTest(unittest.TestCase):
    def test_confirmed_png_bypasses_new_first_frame_and_records_actual_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, patch("videoengine.media._start_service") as wan:
            root = Path(tmp)
            for size in ((480, 640), (80, 90)):
                with self.subTest(size=size):
                    source = root / "selected.png"
                    Image.new("RGB", size, "red").save(source)
                    shot = {"video_model": "h3", "sequence_index": 2, "sequence_length": 3, "selected_frame": {
                        "kind": "candidate", "shot": 2, "version": 3, "image": {"id": "image", "sha256": _sha(source)}}}
                    dest = root / f"clip-{size[0]}"
                    files = prepare_reference(shot, dest, source)
                    record = json.loads((dest / files["receipt"]).read_text(encoding="utf-8"))
                    binding = record["selected_frame"]
                    self.assertEqual((binding["shot"], binding["version"]), (2, 3))
                    self.assertEqual(binding["original_size"], list(size))
                    self.assertEqual(binding["input_size"], [480, 640])
                    self.assertEqual(record["reference"]["source"], "selected_project_frame")
                    actual = dest / files["first_frame"]
                    self.assertEqual(binding["actual_sha256"], _sha(actual))
                    if size == (480, 640):
                        self.assertEqual(actual.read_bytes(), source.read_bytes())
                    else:
                        with Image.open(actual) as adapted:
                            self.assertEqual(adapted.getpixel((0, 0)), (24, 24, 24))
                            self.assertEqual(adapted.getpixel((240, 320)), (255, 0, 0))
            wan.assert_not_called()

    def test_animated_upload_archives_original_and_uses_static_frame_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for format in ("PNG", "WEBP"):
                for aspect, target in (("竖屏", (480, 640)), ("横屏", (640, 480))):
                    with self.subTest(format=format, aspect=aspect):
                        dest = root / f"{format}-{aspect}"
                        dest.mkdir()
                        source = dest / ("upload." + format.lower())
                        first = Image.new("RGB", (480, 640), "red")
                        second = Image.new("RGB", first.size, "blue")
                        first.save(source, format=format, save_all=True, append_images=[second],
                                   duration=[150, 150], loop=0, lossless=True)
                        ref, frame, _, transform = _snapshot_reference(None, {"aspect_ratio": aspect},
                                                                       dest, source, {}, None)
                        self.assertEqual(source.read_bytes(), ref.read_bytes())
                        self.assertNotEqual(ref, frame)
                        with Image.open(ref) as original:
                            self.assertEqual(original.n_frames, 2)
                        with Image.open(frame) as still:
                            self.assertEqual((still.format, still.n_frames, still.size), ("PNG", 1, target))
                            self.assertEqual(still.getpixel((target[0] // 2, target[1] // 2)), (255, 0, 0))
                        self.assertIn("frame 0 (F0)", transform)

    def test_aspect_reaches_reference_video_and_full_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "upload.png"
            image = Image.new("RGB", (100, 200), "red")
            ImageDraw.Draw(image).rectangle((0, 100, 99, 199), fill="blue")
            image.save(source)
            for index, (aspect, size) in enumerate(((None, (480, 640)), ("竖屏", (480, 640)), ("横屏", (640, 480)))):
                with self.subTest(aspect=aspect):
                    dest = root / str(index)
                    dest.mkdir()
                    shot = {"prompt": "窗前的红杯"}
                    if aspect:
                        shot["aspect_ratio"] = aspect
                    for stage in ("reference", "video"):
                        graph = _graph(shot, stage, 3)
                        latent = graph["55"]["inputs"]
                        self.assertEqual((latent["width"], latent["height"]), size)
                        self.assertEqual("start_image" in latent, stage == "video")
                    ref, frame, _, _ = _snapshot_reference(None, shot, dest, source, {}, None)
                    self.assertEqual(_sha(ref), _sha(source))
                    with Image.open(frame) as fitted:
                        self.assertEqual(fitted.size, size)
                        self.assertEqual(fitted.getpixel((0, 0)), (24, 24, 24))
                        self.assertEqual(fitted.getpixel((size[0] // 2, 2)), (255, 0, 0))
                        self.assertEqual(fitted.getpixel((size[0] // 2, size[1] - 3)), (0, 0, 255))
                    output = io.BytesIO()
                    Image.new("RGB", size, "red").save(output, "PNG")
                    output.seek(0)
                    api = Mock()
                    api.open.return_value = output
                    with patch("videoengine.media._job", return_value={"filename": "sample.png"}):
                        ref, frame, _, _ = _snapshot_reference(api, shot, dest, None, {"seed": 3}, None)
                    self.assertEqual(ref, frame)
                    with Image.open(frame) as generated:
                        self.assertEqual(generated.size, size)
