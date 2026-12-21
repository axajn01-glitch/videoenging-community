"""Offline music cues on the film clock. A detected attack is not a bar downbeat."""

from fractions import Fraction
import math
from pathlib import Path
import subprocess

import numpy as np
from scipy import ndimage, signal

from .editing import _ffmpeg


_RATE = 12000
_HOP = 60                      # 5 ms onset resolution
_HZ = _RATE // _HOP
_FORMATS = "wav,mp3,flac,ogg,mov,mp4,m4a,3gp,3g2,mj2"


def _decode(path, seconds):
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ValueError("请选择本地配乐文件。")
    try:
        data = _ffmpeg("-protocol_whitelist", "file,pipe", "-format_whitelist", _FORMATS,
                       "-i", str(source), "-map", "0:a:0", "-t", str(seconds),
                       "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(_RATE),
                       "-f", "s16le", "pipe:1")
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        raise ValueError("无法读取配乐音轨，请检查文件格式和音轨。") from exc
    if len(data) < 2:
        raise ValueError("配乐没有可读取的声音采样。")
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768


def _attacks(samples):
    # Log spectral flux detects new notes even over a sustained chord. Limit the
    # working set of the FFT independently of the length of the imported music.
    size = 512
    frames = np.lib.stride_tricks.sliding_window_view(
        np.pad(samples, (size // 2 + 3 * _HOP, size // 2)), size)[::_HOP]
    window = np.hanning(size).astype(np.float32)
    flux = np.empty(len(frames) - 1, dtype=np.float32)
    kick = np.empty_like(flux)
    for i in range(0, len(flux), 1024):
        spectrum = np.abs(np.fft.rfft(frames[i:i + 1025] * window))
        bass = spectrum[:, :9].sum(axis=1)  # below ~200 Hz
        kick[i:i + len(bass) - 1] = np.maximum(np.diff(bass), 0)
        delta = np.diff(np.log1p(3 * spectrum), axis=0)
        flux[i:i + len(delta)] = np.maximum(delta, 0).sum(axis=1)
    smooth = ndimage.gaussian_filter1d(flux, 1.4)
    novelty = np.maximum(smooth - 1.4 * ndimage.median_filter(smooth, 81), 0)
    # Isolate kick attacks even when steady cymbals mask the broadband flux.
    bass = ndimage.gaussian_filter1d(kick, 1.4)
    bass = np.maximum(bass - 2.3 * ndimage.median_filter(bass, 81), 0)
    bass[bass < max(2., np.median(smooth) * .21)] = 0
    novelty = np.maximum(novelty, bass)
    floor = max(.8, .055 * np.quantile(novelty, .997))
    peaks = signal.find_peaks(novelty, height=floor, distance=22)[0]
    # A positive spectral difference typically precedes the attack by about
    # 8 ms. Account for the 3-hop lead and ignore end padding and file edges.
    ticks = peaks - 1
    keep = (ticks > 3) & (ticks < len(samples) / _HOP - 5)
    return ticks[keep], novelty[peaks[keep]]


def _pulse(ticks, weight):
    """Score periodicity over several beats, then retain only observed beat onsets."""
    if len(ticks) < 4:
        return None
    x = ticks - ticks[0]
    envelope = np.zeros(x[-1] + 12)
    envelope[x + 5] = np.sqrt(weight)
    envelope = ndimage.gaussian_filter1d(envelope, 2.7)
    ac = signal.correlate(envelope, envelope)[len(envelope) - 1:]
    ac /= ac[0]
    periods = np.arange(60, min(219, x[-1] // 3 + 3))
    if not periods.size:
        return None
    # Seconds per beat between .30 and 1.09. A weak tempo prior resolves
    # subdivisions for syncopated music. Do not halve a clear fast pulse.
    if len(ac) <= 4 * periods[-1]:
        ac = np.pad(ac, (0, 4 * periods[-1] + 1 - len(ac)))
    scores = sum(factor * ac[k * periods] for k, factor in
                 ((1, .52), (2, .22), (3, .10), (4, .16)))
    prior = .09 if weight.std() < .35 * weight.mean() else .55
    best = np.argmax(scores * np.exp(-prior * np.log2(periods / 104) ** 2))
    period = periods[best]
    evidence = scores[best]
    if evidence < .29 or ac[period] < .24:
        return None
    # A fractional period prevents phase drift over a long window. Fold
    # the observed attacks around one cycle and choose its strongest phase.
    if 0 < best < len(scores) - 1:
        a, b, c = scores[best - 1:best + 2]
        if b > max(a, c):
            period += float(.5 * (a - c) / (a - 2 * b + c))
    slots = round(period)
    phases = np.rint(x / period * slots).astype(int) % slots
    folded = np.bincount(phases, weights=weight, minlength=slots)
    phase = np.argmax(ndimage.gaussian_filter1d(folded, 4, mode="wrap")) * period / slots
    steps = np.rint((x - phase) / period)
    sync = np.abs(x - (steps * period + phase)) <= min(10, period * .10)
    if sync.sum() < 4:
        return None
    span = np.ptp(steps[sync]) + 1
    coverage = sync.sum() / span
    if coverage < .5:
        return None
    slope, _ = np.polyfit(steps[sync], x[sync], 1, w=np.sqrt(weight[sync]))
    confidence = min(.99, (.8 * evidence + .35 * coverage) * min(1, sync.sum() / 6))
    if confidence < .42:
        return None
    return 60 * _HZ / slope, confidence, ticks[sync]


def _track(ticks, strength, seconds):
    # Local windows follow tempo changes. The 4 s core chooses which evidence
    # to keep, so adjacent windows never emit a duplicate beat.
    tempos, scores, beats = [], [], []
    step = 4 * _HZ
    stop = math.ceil(seconds * _HZ)
    for start in range(0, stop, step):
        end = min(start + step, stop)
        lo, hi = np.searchsorted(ticks, [start - step, end + step])
        pulse = _pulse(ticks[lo:hi], strength[lo:hi])
        if pulse is None:
            continue
        tempo, score, observed = pulse
        core = observed[(observed >= start) & (observed < end)]
        if len(core):
            beats.extend(core)
            tempos.extend([tempo] * len(core))
            scores.extend([score] * len(core))
    if not scores:
        return [], None, 0.
    return [float(i / _HZ) for i in beats], round(float(np.median(tempos)), 1), round(float(np.mean(scores)), 3)


def analyze(path, *, seconds):
    """Read up to the film duration from music time zero, without looping shorter music."""
    if not isinstance(seconds, (int, float, Fraction)) or isinstance(seconds, bool) or not 0 < seconds <= 600:
        raise ValueError("请提供 600 秒以内的有效分析时长。")
    pcm = _decode(path, float(seconds))
    duration = len(pcm) / _RATE
    amplitude = np.abs(pcm)
    peak = float(amplitude.max())
    # At most 960 columns, proportional to actual audio duration, not film duration.
    stride = max(_HOP, math.ceil(len(pcm) / 960))
    levels = np.maximum.reduceat(amplitude, np.arange(0, len(pcm), stride))
    peaks = [round(float(n), 4) for n in levels / max(.003, peak)]
    beats, bpm, confidence, accents = [], None, 0., []
    if duration >= .2 and peak >= .003:
        ticks, strength = _attacks(pcm)
        if ticks.size:
            beats, bpm, confidence = _track(ticks, strength, duration)
            accents = [float(t / _HZ) for t in ticks[strength >= max(1.5, .32 * strength.max())]]
    if beats:
        message = f"检测到 {len(beats)} 个拍点，参考速度约 {bpm:g} BPM。"
    elif accents:
        message = "节奏不稳定，仅标出清晰的局部重音。"
    else:
        message = "没有检测到可靠拍点，可手动调整切点。"
    return {"beats": beats, "bpm": bpm, "confidence": confidence,
            "accents": accents, "peaks": peaks, "duration": round(duration, 6), "message": message}


def suggest(analysis, *, cut_frame, fps, minimum, maximum):
    """Return a relative frame offset, including zero, or None. Never clamp to an off-beat frame."""
    if any(type(v) is not int for v in (cut_frame, minimum, maximum)) or cut_frame < 0:
        raise ValueError("切点位置和可调整范围需使用整数帧。")
    rate = Fraction(str(fps))
    if rate <= 0:
        raise ValueError("请提供有效的影片帧率。")
    for field in ("beats", "accents"):
        options = []
        for time in analysis.get(field, []):
            frame = rate * Fraction(str(time))
            offset = round(frame) - cut_frame
            if minimum <= offset <= maximum:
                options.append((abs(frame - cut_frame), offset))
        if options:
            return min(options)[1]
    return None
