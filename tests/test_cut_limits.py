"""Local audio size and timeline limits for the cut desk. No real project input."""
import base64
import io
from pathlib import Path
import shutil
import tempfile
import unittest
import wave
from unittest.mock import patch

from aiohttp import web
from videoengine import cut_desk


class MusicCaps(unittest.TestCase):
    def test_exact_size_and_one_extra_byte_even_with_same_encoded_length(self):
        limit = 14 * 1024 * 1024
        self.assertEqual(limit, cut_desk._AUDIO_BYTES)
        encoded = base64.b64encode(bytes(limit + 1)).decode("ascii")
        self.assertEqual(len(encoded), 4 * ((limit + 2) // 3))
        with tempfile.TemporaryDirectory() as td, patch.object(cut_desk.editing, "_ffmpeg") as ff:
            with self.assertRaisesRegex(ValueError, "14 MiB"):
                cut_desk._decode_audio(encoded, td, 2)
            ff.assert_not_called()
            self.assertEqual(list(Path(td).iterdir()), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "local ffmpeg required")
    def test_valid_14_mib_waveform_decodes_only_the_requested_time(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setparams((1, 2, 24000, 0, "NONE", ""))
            handle.writeframes(bytes(14 * 1024 * 1024 - 44))
        self.assertEqual(len(buf.getvalue()), cut_desk._AUDIO_BYTES)
        with tempfile.TemporaryDirectory() as td:
            path = cut_desk._decode_audio(base64.b64encode(buf.getvalue()).decode("ascii"), td, 1)
            with wave.open(str(path), "rb") as handle:
                self.assertEqual((handle.getnframes(), handle.getframerate()), (48000, 48000))

    def test_ten_minutes_inclusive(self):
        with tempfile.TemporaryDirectory() as td, patch.object(cut_desk.editing, "_ffmpeg") as ff:
            def record(*args):
                self.assertEqual(float(args[args.index("-t") + 1]), 600)
                Path(args[-1]).write_bytes(bytes(256))
            ff.side_effect = record
            self.assertTrue(cut_desk._decode_audio("YQ==", td, 600).is_file())
            for seconds in (0, -1, 600.01, float("inf"), float("nan")):
                with self.assertRaisesRegex(ValueError, "10 分钟"):
                    cut_desk._decode_audio("YQ==", td, seconds)
            ff.assert_called_once()

    def test_unexpected_preview_and_render_fields(self):
        data = dict(job="a", token="b", left=1, right=2)
        for option in ({"action":"inspect", "music":"YQ=="}, {"action":"visual","offset":2},
                       {"action":"render","offset":0,"gain":0,"music":"YQ=="},
                       {"action":"render","offset":True}, {"action":"beats","music":""}):
            with self.assertRaises(web.HTTPBadRequest):
                cut_desk._validate({**data, **option})
