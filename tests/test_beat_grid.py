"""Actual PCM, transcoded audio, tempo drift and source-bound cut suggestions."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from videoengine.beat_grid import analyze, suggest


_RATE = 24000


def pulse_track(duration, onsets):
    pcm = np.zeros(round(_RATE * duration))
    t = np.arange(2400) / _RATE
    # Tonal click plus short percussive attack.
    click = .55 * np.exp(-70*t) * np.cos(2*np.pi*730*t)
    for onset in onsets:
        start = round(onset * _RATE)
        part = pcm[start:start + len(click)]
        part += click[:len(part)]
    return pcm


@unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
class BeatAnalysis(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.audio = Path(temp.name) / "配乐 clip.wav"

    def write_audio(self, samples):
        with wave.open(str(self.audio), "wb") as f:
            f.setparams((1, 2, _RATE, 0, "NONE", ""))
            f.writeframes((samples.clip(-1, 1) * 32767).astype("<i2").tobytes())

    def test_tempos_phase_and_real_frame_offsets(self):
        for tempo in (63, 96, 123, 141, 180):
            with self.subTest(tempo=tempo):
                times = np.arange(.21, 13.85, 60 / tempo)
                self.write_audio(pulse_track(14, times))
                info = analyze(self.audio, seconds=16)
                self.assertAlmostEqual(info["duration"], 14)
                self.assertAlmostEqual(info["bpm"], tempo, delta=.5)
                self.assertTrue(.42 <= info["confidence"] <= 1)
                self.assertTrue(all(0 <= p <= 1 for p in info["peaks"]))
                self.assertTrue(1 <= len(info["peaks"]) <= 960)
                self.assertTrue(json.dumps(info, allow_nan=False))
                self.assertEqual(len(info["beats"]), len(times))
                np.testing.assert_allclose(info["beats"], times, atol=.012)
                offset = suggest(info, cut_frame=60, fps=24, minimum=-15, maximum=15)
                nearest = min(times, key=lambda sec: abs(sec-2.5))
                self.assertLessEqual(abs((60 + offset) / 24 - nearest), 1 / 24)

    def test_kick_in_a_noisy_mix(self):
        t = np.arange(12 * _RATE) / _RATE
        phase = (t + .16) % (60 / 136)
        bass = np.sin(2 * np.pi * 60 * phase) * np.exp(-18 * phase) * .45
        hiss = np.random.default_rng(29).normal(0, .055, size=t.shape)
        self.write_audio(bass + hiss)
        info = analyze(self.audio, seconds=12)
        self.assertAlmostEqual(info["bpm"], 136, delta=.5)
        self.assertGreaterEqual(len(info["beats"]), 24)

    def test_silence_sustained_tone_and_background_hiss(self):
        self.assertIsNone(suggest({}, cut_frame=16, fps=16, minimum=-4, maximum=4))
        for track in (np.zeros(_RATE*4), np.zeros(100),
                      np.sin(2*np.pi*440*np.arange(_RATE*5)/_RATE) * .25,
                      np.random.default_rng(44).normal(0, .08, _RATE*5)):
            self.write_audio(track)
            info = analyze(self.audio, seconds=10)
            self.assertEqual(info["beats"], [])
            self.assertEqual(info["accents"], [])
            self.assertIsNone(info["bpm"])
            self.assertEqual(info["confidence"], 0)
            self.assertIsNone(suggest(info, cut_frame=16, fps=16, minimum=-12, maximum=12))

    def test_isolated_onsets_do_not_invent_tempo(self):
        self.write_audio(pulse_track(5, [.75, 1.25, 3.5]))
        info = analyze(self.audio, seconds=2)
        self.assertIsNone(info["bpm"])
        self.assertEqual(info["beats"], [])
        np.testing.assert_allclose(info["accents"], [.75, 1.25], atol=.01)
        self.assertEqual(suggest(info, cut_frame=14, fps=16, minimum=-2, maximum=1), -2)

    def test_changing_tempo_and_missing_middle(self):
        times = np.concatenate([np.arange(.2, 8, .75), np.arange(12.125, 20, .4)])
        self.write_audio(pulse_track(20, times))
        beats = analyze(self.audio, seconds=20)["beats"]
        self.assertEqual(beats, sorted(set(beats)))
        self.assertGreaterEqual(len(beats), .75*len(times))
        self.assertLess(beats[0], .25)
        self.assertGreater(beats[-1], 19)
        for detected in beats:
            self.assertLessEqual(min(abs(times - detected)), .012)

    def test_audio_in_supported_containers(self):
        self.write_audio(pulse_track(7, np.arange(.2, 7, .5)))
        for ext in (".mp3", ".flac", ".m4a", ".ogg"):
            dest = self.audio.with_suffix(ext)
            with self.subTest(format=ext):
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i",
                                str(self.audio), str(dest)], check=True)
                info = analyze(dest, seconds=6)
                self.assertAlmostEqual(info["bpm"], 120, delta=.5)
                self.assertEqual(info["duration"], 6)
                self.assertGreaterEqual(len(info["beats"]), 11)

    def test_reject_playlists_invalid_streams_and_unbounded_decode(self):
        self.write_audio(pulse_track(3, [.3, .8, 1.3, 1.8]))
        fake = self.audio.with_name("not-music.wav")
        for content in ("ffconcat version 1.0\nfile '配乐 clip.wav'\n", "plain text"):
            fake.write_text(content, encoding="utf-8")
            with self.assertRaises(ValueError):
                analyze(fake, seconds=5)
        for seconds in (0, -1, 601, True, None, "5", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                analyze(self.audio, seconds=seconds)


class FrameOffsets(unittest.TestCase):
    def test_asymmetric_handles_are_inclusive_without_clamping(self):
        info = {"beats": [2.0, 2.625, 3.0], "accents": [2.5]}
        self.assertEqual(suggest(info, cut_frame=60, fps=24, minimum=-12, maximum=3), 3)
        self.assertEqual(suggest(info, cut_frame=60, fps=24, minimum=-12, maximum=2), -12)
        self.assertEqual(suggest(info, cut_frame=60, fps=24, minimum=-4, maximum=2), 0)
        self.assertIsNone(suggest(info, cut_frame=60, fps=24, minimum=1, maximum=2))
        self.assertIsNone(suggest(info, cut_frame=60, fps=24, minimum=3, maximum=1))

    def test_fractional_rates_do_not_accumulate_drift(self):
        fps = Fraction(24000, 1001)
        for value in (fps, str(fps), float(fps)):
            self.assertEqual(suggest({"beats": [300]}, cut_frame=7200, fps=value,
                                     minimum=-8, maximum=8), -7)
        with self.assertRaises(ValueError):
            suggest({"beats": [2]}, cut_frame=2, fps=0, minimum=-10, maximum=10)
