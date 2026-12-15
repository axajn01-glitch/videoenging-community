"""Frame-accurate local rough cuts, original procedural ambience and offline narration."""

from array import array
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
from statistics import median, pstdev
import subprocess
from tempfile import TemporaryDirectory
import wave

from benchmark.step2.run import probe_video


FILES = {"video": "rough-cut.mp4", "cover": "cover.jpg", "title": "title.txt", "receipt": "edit.json"}
SAMPLE_RATE = 24000


def _run(args):
    result = subprocess.run(args, capture_output=True, timeout=240,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        details = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"{Path(args[0]).name} 未能完成处理：{details[-1800:]}")
    return result.stdout


def _ffmpeg(*args):
    return _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args])


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _prop_request(value, count):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("统一道具外观需要指定参考镜、适用镜号和颜色。")
    ref = value.get("reference_shot")
    targets = value.get("shots")
    color = value.get("color")
    if type(ref) is not int or not 1 <= ref <= count:
        raise ValueError("道具参考镜号超出当前分镜范围。")
    if not isinstance(targets, list) or not targets or any(
        type(i) is not int or not 1 <= i <= count or i == ref for i in targets
    ):
        raise ValueError("道具处理需要指定参考镜以外的有效镜号。")
    if not isinstance(color, str) or not color.strip():
        raise ValueError("请指定要统一外观的道具颜色。")
    return {"reference_shot": ref, "shots": sorted(set(targets)), "color": color.strip()}


def _frames(path):
    # A low-resolution luma read is sufficient for black frames, freezes and motion onsets.
    block = 32 * 24
    raw = _ffmpeg("-i", str(path), "-map", "0:v:0", "-vf", "scale=32:24:flags=area,format=gray",
                  "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1")
    return [raw[start:start + block] for start in range(0, len(raw), block)]


def _terminal_blend(frames, changes, wanted):
    # The final Wan temporal latent covers four decoded frames. Only remove a
    # tail that fits in the trim handles and visibly loses contrast as it jumps.
    for i in range(max(wanted, len(frames) - 4, 8), len(frames)):
        before = frames[i - 8:i]
        contrast = median(pstdev(f) for f in before)
        motion = median(changes[i - 8:i])
        if contrast < 8 or changes[i] < max(6, 2 * motion):
            continue
        tail = [pstdev(f) for f in frames[i:]]
        if tail[0] < .9 * contrast and max(tail) < .91 * contrast and tail[-1] < .8 * contrast:
            return {"first_excluded_frame": i, "excluded_frames": len(tail),
                    "previous_median_luma_std": round(contrast, 3),
                    "tail_luma_std": [round(level, 3) for level in tail],
                    "previous_median_abs_frame_change": round(motion, 3),
                    "first_excluded_abs_frame_change": round(changes[i], 3)}
    return None


def _interval(frames, wanted, keep_ending=False, report=None, *, full_h3_fps=None):
    if wanted < 1 or len(frames) < wanted:
        raise ValueError(f"素材共 {len(frames)} 帧，剪辑需要 {wanted} 帧。请补足源片时长。")
    deltas = [0.0]
    for left, right in zip(frames, frames[1:]):
        deltas.append(sum(abs(a - b) for a, b in zip(left, right)) / len(left))
    dark = [max(frame) < 12 for frame in frames]

    # Of the frame-exact contiguous takes, avoid black/frozen edges, then favour the
    # take nearest the approved opening pose. Never repeat, reverse or stretch frames.
    def cost(start):
        stop = start + wanted
        if keep_ending:
            return sum(dark[start:stop]), -start
        frozen = sum(delta < 0.04 for delta in deltas[start + 1 : stop])
        return sum(dark[start:stop]), frozen, start

    end = len(frames)
    if keep_ending and full_h3_fps is None:
        blend = _terminal_blend(frames, deltas, wanted)
        if blend:
            end = blend["first_excluded_frame"]
            if report is not None:
                report["terminal_blend"] = blend
    last_start = end - wanted
    if keep_ending and full_h3_fps:
        onset = _first_reaction(frames, full_h3_fps)
        if onset is not None:
            last_start = min(last_start, max(0, onset - max(1, round(0.12 * full_h3_fps))))
        if report is not None:
            report["opening_check"] = {
                "first_sustained_motion_frame": onset,
                "latest_start_with_opening": last_start,
                "available_tail_frames": end - wanted,
            }
    start = min(range(last_start + 1), key=cost)
    return start, deltas[start : start + wanted]


def _subject_change(opening, frame):
    # Subtract global brightness shifts. Find a coherent 8x8 area moving more
    # than the surrounding 32x24 image, so isolated pixels cannot trigger a bell.
    signed = [b - a for a, b in zip(opening, frame)]
    drift = median(signed)
    changed = [abs(value - drift) for value in signed]
    cells = []
    for top in range(2, 18, 4):
        row = []
        for left in range(4, 28, 4):
            box = sum(sum(changed[y * 32 + left:y * 32 + left + 4]) for y in range(top, top + 4))
            row.append(box / 16)
        cells.append(row)
    local = max((sum(cells[y][x:x + 2]) + sum(cells[y + 1][x:x + 2])) / 4
                for y in range(3) for x in range(5))
    return local - median(value for row in cells for value in row)


def _first_reaction(frames, fps):
    departures = [_subject_change(frames[0], frame) for frame in frames]
    threshold = max(4.0, min(9.0, 0.24 * max(departures)))
    hold = max(2, round(0.18 * fps))
    for index in range(1, len(frames) - hold + 1):
        if min(departures[index:index + hold]) >= threshold:
            earliest = max(1, index - round(fps / 3))
            while index > earliest and departures[index - 1] >= threshold * 0.55:
                index -= 1
            return index
    return None


def _set_down(motion, fps, planned):
    # A contact sound for a return follows the pickup. Look in the return half
    # for activity settling; keep a late planned beat when the footage is ambiguous.
    middle = len(motion) // 2
    window = max(2, round(0.3 * fps))
    fallback = max(planned, round((len(motion) - 1) * 0.8))
    if len(motion) - middle <= window * 2:
        return fallback, "planned_return_phase"
    levels = [sum(motion[i:i + window]) / window for i in range(middle, len(motion) - window + 1)]
    peak = max(range(len(levels)), key=levels.__getitem__)
    if levels[peak] >= 1.0:
        for index in range(peak + 1, len(levels)):
            if levels[index] <= 0.48 * levels[peak]:
                return middle + index, "motion_settles_in_return_phase"
    return fallback, "planned_return_phase"


def _eye_region(gray):
    """Evaluate the bundled pico frontal-face cascade over a low-resolution opening frame."""
    import numpy as np

    detector = (Path(__file__).resolve().parents[1] / "third_party/pico/facefinder").read_bytes()
    depth, trees = np.frombuffer(detector, dtype="<i4", count=2, offset=8)
    leaves = 1 << int(depth)
    tree_type = np.dtype(
        [("offsets", "i1", (leaves - 1, 4)), ("prediction", "<f4", leaves), ("threshold", "<f4")]
    )
    cascade = np.frombuffer(detector, dtype=tree_type, count=trees, offset=16)
    height, width = gray.shape
    windows = []
    for scale in np.unique(np.geomspace(18, min(height, width) * 0.82, 16).astype(int)):
        pad = (scale + 1) // 2
        step = max(2, round(scale * 0.075))
        y, x = np.mgrid[pad : height - pad : step, pad : width - pad : step]
        windows.append(np.stack([y.ravel(), x.ravel(), np.full(y.size, scale)], axis=1))
    candidates = np.concatenate(windows)
    scores = np.zeros(len(candidates))
    for tree in cascade:
        if not len(candidates):
            return None
        y, x, scale = candidates.T
        idx = np.ones(len(candidates), dtype=int)
        for _ in range(depth):
            y1, x1, y2, x2 = (tree["offsets"][idx - 1] * scale[:, None]).T // 256
            idx = 2 * idx + (gray[y + y1, x + x1] <= gray[y + y2, x + x2])
        scores += tree["prediction"][idx - leaves]
        keep = scores > tree["threshold"]
        candidates, scores = candidates[keep], scores[keep]
    if not len(candidates):
        return None
    scores -= cascade[-1]["threshold"]
    clusters = []
    for y, x, side in candidates:
        ys, xs, ss = candidates.T
        overlap = (
            ((ys - y) ** 2 + (xs - x) ** 2 < (0.27 * side) ** 2) & (ss >= 0.66 * side) & (ss <= 1.5 * side)
        )
        quality = scores[overlap].sum()
        if overlap.sum() >= 2 and quality >= 6:
            clusters.append((quality, *np.average(candidates[overlap], weights=scores[overlap], axis=0)))
    if not clusters:
        return None
    _, y, x, side = max(clusters)
    return (
        max(0, round(x - 0.46 * side)),
        max(0, round(y - 0.39 * side)),
        min(width, round(x + 0.46 * side)),
        min(height, round(y + 0.10 * side)),
    )


def _face_reaction(path, start, count, fps):
    """Locate the turn into the held reaction pose in the selected cut."""
    import av
    import numpy as np
    from PIL import Image

    frames = []
    with av.open(str(path)) as clip:
        for i, frame in enumerate(clip.decode(video=0)):
            if i >= start + count:
                break
            if i >= start:
                frames.append(
                    frame.reformat(
                        width=160, height=round(frame.height * 160 / frame.width), format="rgb24"
                    ).to_ndarray()
                )
    if len(frames) < 4:
        return None
    h, w = frames[0].shape[:2]
    # A profile turned towards a window need not be detectable in the opening.
    # A frontal pose later in the same static shot still locates the face.
    boxes = [_eye_region(np.asarray(Image.fromarray(frames[idx]).convert("L")))
             for idx in range(0, len(frames), max(1, round(0.40 * fps)))]
    boxes = [box for box in boxes if box is not None]
    if not boxes:
        return None
    # Use a real, representative detection. Averaging two distant faces would
    # put the measurement over background between them.
    centre = np.median(boxes, axis=0)
    bbox = min(boxes, key=lambda box: np.abs(centre - box).sum())
    x0, y0, x1, y1 = bbox

    def patch(rgb):
        return np.asarray(Image.fromarray(rgb[y0:y1, x0:x1]).convert("L"), dtype=float)

    patches = np.stack([patch(rgb) for rgb in frames])
    patches -= np.median(patches, axis=(1, 2))[:, None, None]
    lag = max(2, round(0.12 * fps))
    # Earlier movement can be a glance *away* from the eventual destination.
    # Prefer sustained motion that actually brings the face towards its last
    # pose. Subtracting the median luminance rejects a light switching on.
    ending = np.median(patches[-max(2, round(0.24 * fps)):], axis=0)
    distance = np.abs(patches - ending).mean(axis=(1, 2))
    farthest = int(np.argmax(distance))
    amplitude = distance[farthest] - np.median(distance[-lag:])
    motion = np.zeros(len(patches))
    if len(patches) > lag:
        motion[lag:] = np.abs(patches[lag:] - patches[:-lag]).mean(axis=(1, 2))
    ahead = max(lag + 1, round(0.36 * fps))
    if amplitude >= 6:
        for i in range(max(lag, farthest), len(patches) - ahead):
            if (min(motion[i:i + 2]) >= max(2.0, 0.075 * amplitude)
                    and distance[i] - np.median(distance[i + lag:i + ahead + 1]) >= 0.12 * amplitude):
                return {
                    "frame": max(1, i - lag // 2),
                    "region_xyxy": list(bbox),
                    "detector": "pico-frontalface",
                    "event": "turn_towards_settled_pose",
                    "measurement_size": [w, h],
                }

    ref = patch(frames[0])
    signals = []
    for rgb in frames:
        delta = patch(rgb) - ref
        signals.append(float(np.abs(delta - np.median(delta)).mean()))
    hold = max(2, round(0.14 * fps))
    # Adaptive amplitude rejects tiny luma/code noise, while retaining a small initial eye shift.
    threshold = max(3.5, 0.14 * np.percentile(signals, 90))
    for i in range(1, count - hold + 1):
        if min(signals[i : i + hold]) >= threshold:
            while i > 1 and signals[i - 1] >= 0.65 * threshold:
                i -= 1
            return {
                "frame": i,
                "region_xyxy": list(bbox),
                "detector": "pico-frontalface",
                "measurement_size": [w, h],
            }
    return None


def _timed_cues(shot, fps, motion, frames, *, source=None, start=0, prop=""):
    result = []
    action = " ".join(
        [shot.get("confirmed_shot", ""), shot.get("motion_prompt", ""), *shot.get("motion_beats", [])]
    )
    for cue in shot.get("sound_cues", []):
        kind = cue["kind"]
        if kind not in {"bell", "cup", "door", "footsteps", "wind", "rain"}:
            raise ValueError(f"分镜包含未支持的声音类型：{kind}")
        requested = float(cue["at_seconds"])
        at = max(0, min(len(motion) - 1, round(requested * fps)))
        method = "storyboard"
        observed = {}
        description = cue.get("description", "")
        if kind == "bell" and source and re.search(r"抬眼|抬头|转头|转向|望向|闻声|循声|看向|门口", action):
            face = _face_reaction(source, start, len(frames), fps)
            if face:
                onset = face["frame"]
                at = max(0, onset - max(1, round(0.12 * fps)))
                method = "bell_before_sustained_face_region_change"
                observed = {"motion_onset_seconds": round(onset / fps, 6), "face_observation": face}
            else:
                method = "planned_bell_no_resolved_face_reaction"
        elif kind == "bell" and re.search(
            r"铃.{0,18}(?:后|触发|闻声|引起|转|抬头|望向|反应)", description + action
        ):
            onset = _first_reaction(frames, fps)
            if onset is not None:
                at = max(0, onset - max(1, round(0.12 * fps)))
                method = "before_first_sustained_local_motion"
                observed = {"motion_onset_seconds": round(onset / fps, 6)}
        elif kind == "bell":
            # A bell precedes the reaction. Snap only to a clear motion onset near its planned beat.
            candidates = [
                index
                for index in range(max(2, at - round(fps / 3)), min(len(motion), at + round(fps * 0.8) + 1))
                if motion[index] > max(1.4, 1.7 * motion[index - 1])
            ]
            if candidates:
                onset = min(candidates, key=lambda index: abs(index - at))
                at = max(0, onset - max(1, round(0.12 * fps)))
                method = "before_nearby_motion_onset"
        elif (
            kind == "cup"
            and re.search(r"放回|放下|搁回|放到|落回|落桌|放在原", action)
            and re.search(r"台面|桌面|桌上|放回|落下|落桌|着桌|落杯|[碰触撞击]到?桌", description)
        ):
            from .retake import cup_travel

            measurement = (
                cup_travel(source, start, start + len(frames), fps, prop + " " + action) if source else None
            )
            if measurement:
                at, method = measurement["set_down_frame"], "tracked_cup_base_returns_to_rest"
                observed = {"cup_observation": measurement}
            else:
                at, method = _set_down(motion, fps, at)
        result.append(
            {
                "kind": kind,
                "description": description,
                "planned_seconds": requested,
                "at_seconds": round(at / fps, 6),
                "timing": method,
                **observed,
            }
        )
    return result


def _bed(shot, plan):
    segment_index = shot.get("segment_index", 1)
    segments = plan.get("segments", [])
    scene = segments[segment_index - 1].get("text", "") if 1 <= segment_index <= len(segments) else ""
    words = " ".join([shot.get("confirmed_shot", ""), shot.get("visual_prompt", ""), scene])
    if re.search(r"咖啡馆|咖啡店|餐馆|餐厅|酒吧|café|cafe|restaurant", words, re.I):
        return "public_interior"
    # A scene may mix Chinese and English. Match weather words, not "train" or "terrain".
    if re.search(r"下雨|雨中|雨天|雨滴|雨声|(?<![a-z])rain(?:s|y|ing|ed|fall|drops?|storms?)?(?![a-z])", words, re.I):
        return "rain"
    location = str(shot.get("setting") or "") + " " + words
    if re.search(r"车厢|(?:train|subway|metro) (?:car(?:riage)?|interior)\b", location, re.I):
        return "public_interior"
    if re.search(r"户外|街道|森林|山坡|公园|树林|海边|旷野|草地|田野|EXT\.", words, re.I):
        return "outdoor"
    return "room_tone"


def _tracks(plan, sources, digests, output_dir, sound, retained=None):
    tracks = []
    cursor = 0
    for index, (shot, path, digest) in enumerate(zip(plan["shots"], sources, digests), start=1):
        if retained and index in retained:
            track = dict(retained[index])
            if track["source_sha256"] != digest or track["sound"]["mode"] != sound:
                raise ValueError(f"第 {index} 镜与原版绑定的素材或声音不一致。")
            if track["speed"] != 1.0:
                raise ValueError("当前剪辑器无法复用该速度设置。")
            rate = Fraction(track["fps"])
            length = track["out_frame_exclusive"] - track["in_frame"]
            track.update(source=Path(os.path.relpath(path, output_dir)).as_posix(),
                         timeline_start=float(cursor / rate), timeline_end=float((cursor + length) / rate))
            tracks.append(track)
            cursor += length
            continue
        info = probe_video(path)
        if not info:
            raise RuntimeError("本机缺少 ffprobe，无法读取镜头规格。")
        rate = Fraction(info["avg_frame_rate"])
        if tracks and (rate != Fraction(tracks[0]["fps"]) or
                       [info["width"], info["height"]] != tracks[0]["size"]):
            raise ValueError(f"第 {index} 镜的实际画幅或帧率与第一镜不同。请使用本版统一的生成规格。")
        wanted = round(float(shot["duration_seconds"]) * rate)
        frames = _frames(path)
        action = " ".join(str(shot.get(k) or "") for k in ("confirmed_shot","action","end_state"))
        backend = shot.get("video_model")
        source_receipt = Path(path).with_name("receipt.json")
        if backend in (None, "auto") and source_receipt.is_file():
            origin = json.loads(source_receipt.read_text(encoding="utf-8"))
            if origin.get("video", {}).get("sha256") == digest:
                backend = origin.get("video_backend")
        h3_ending = backend == "h3" and re.search(
            r"放回|放下|松开|松手|落回|走出|出画|离开|空座|\b(?:release|leav|exit|set.{0,12}down)\w*",action,re.I)
        keep_ending = shot.get("return_to_opening") is True or bool(h3_ending)
        quality = {}
        start, motion = _interval(frames, wanted, keep_ending, quality,
                                  full_h3_fps=float(rate) if h3_ending else None)
        # The timing guide is relative to the approved opening, not the source's trim handles.
        # Keep those frames at their original speed even when there is little motion in them.
        performance = None
        if source_receipt.is_file() and shot.get("retake_instruction"):
            origin = json.loads(source_receipt.read_text(encoding="utf-8"))
            if origin.get("video", {}).get("sha256") == digest:
                performance = origin.get("performance_timing")
        if performance:
            from .performance_timing import measured_opening
            start, timing_review = measured_opening(path,performance,wanted,float(rate))
            selected_frames = frames[start:start+wanted]
            motion = [0.0] + [sum(abs(a-b) for a,b in zip(left,right))/len(left)
                              for left,right in zip(selected_frames,selected_frames[1:])]
        cues = [] if sound == "无声" else _timed_cues(
            shot, float(rate), motion, frames[start:start + wanted], source=path, start=start,
            prop=plan.get("references",{}).get("prop",""))
        duration = float(wanted / rate)
        track = {"shot": index, "title": shot.get("title", ""),
                 "source": Path(os.path.relpath(path, output_dir)).as_posix(),
                 "source_sha256": digest, "source_frames": len(frames), "fps": str(rate),
                 "size": [info["width"], info["height"]], "in_frame": start, "out_frame_exclusive": start + wanted,
                 "in_seconds": float(start / rate), "out_seconds": float((start + wanted) / rate),
                 "timeline_start": float(cursor / rate), "timeline_end": float((cursor + wanted) / rate),
                 "duration_seconds": duration, "speed": 1.0, "picture_treatment": "hard_cut_original_framing",
                 "selection": ("contiguous_window_fewest_black_then_latest_ending" if keep_ending else
                               "contiguous_window_fewest_black_then_frozen_frames_then_earliest_opening"),
                 "sound": {"mode": sound, "bed": _bed(shot, plan) if sound != "无声" else None,
                           "cues": cues, "narration": shot.get("narration", "") if sound == "旁白" else ""}}
        if quality:
            track.update(quality, selection=("latest_contiguous_ending_with_opening_pose"
                        if "opening_check" in quality else "contiguous_window_before_outlying_end_guide_blend"))
        if performance:
            track["selection"] = "original_rate_timed_opening"
            track["requested_pause_seconds"] = performance["seconds"]
            track["timing_review"] = timing_review
        tracks.append(track)
        cursor += wanted
    return tracks


def _ambience(samples, profile, seed):
    # Original noise beds. Two overlapping filtered noise bands suggest distant
    # room activity; irregular slow gain variations avoid repeating a short loop.
    rng = random.Random(seed)
    out = array("h")
    low = mid = slow_gain = target = 0.0
    band, hiss, gain = {"room_tone": (0.12, 0.006, 0.45), "public_interior": (0.18, 0.009, 0.75),
                        "outdoor": (0.12, 0.025, 0.85), "rain": (0.29, 0.06, 0.65)}[profile]
    for i in range(samples):
        if i % 2400 == 0:
            target = rng.uniform(0.45, 1)
        slow_gain += 0.0007 * (target - slow_gain)
        noise = rng.uniform(-1, 1)
        low += 0.015 * (noise - low)
        mid += 0.11 * (noise - mid)
        sample = gain * slow_gain * (0.32 * low + band * (mid - low) + hiss * noise)
        fade = min(1.0, i / 280, (samples - i - 1) / 280)
        out.append(round(sample * 32767 * fade))
    return out


def _effect(track, cue, seed):
    """Synthesize original local foley directly into the cut at the measured sample."""
    rng = random.Random(seed)
    kind = cue["kind"]
    offset = round(cue["at_seconds"] * SAMPLE_RATE)
    durations = {"bell": 1.65, "cup": 0.45, "door": 0.55, "footsteps": 1.75, "wind": 2.5, "rain": 2.5}
    end = min(len(track) - offset, round(durations[kind] * SAMPLE_RATE))
    smooth_noise = 0.0
    for i in range(end):
        t = i / SAMPLE_RATE
        noise = rng.uniform(-1, 1)
        smooth_noise += 0.10 * (noise - smooth_noise)
        if kind in {"bell", "cup"}:
            hits = (0, 0.14) if kind == "bell" else (0,)
            base = 1290 if kind == "bell" else 2250
            decay = 3.5 if kind == "bell" else 22
            value = 0.0
            for hit in hits:
                age = t - hit
                if age >= 0:
                    modes = sum(level * math.sin(math.tau * base * ratio * age) * math.exp(-decay * ratio * age)
                                for ratio, level in ((1.0, 0.15), (1.47, 0.075), (2.61, 0.04)))
                    value += (modes + 0.11 * noise * math.exp(-95 * age)) * min(1.0, age / 0.003)
        elif kind in {"door", "footsteps"}:
            spacing = 0.52 if kind == "footsteps" else 0.55
            age = t % spacing
            value = (math.sin(math.tau * (100 - 65 * age) * age) * 0.15 + 0.38 * smooth_noise) * math.exp(-19 * age)
        else:
            envelope = math.sin(math.pi * i / max(1, end)) ** 2
            value = (smooth_noise * 0.21 + noise * (0.035 if kind == "rain" else 0)) * envelope
        fade = min(1.0, i / 64, (end - i - 1) / 360)
        mixed = track[offset + i] + round(32767 * value * fade)
        track[offset + i] = max(-32768, min(32767, mixed))


_SPEAK = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$entries = Get-Content -LiteralPath $env:VIDEOENGINE_VOICE_JOBS -Raw -Encoding UTF8 | ConvertFrom-Json
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,
        [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [Globalization.CultureInfo]::GetCultureInfo('zh-CN'))
    if ($voice.Voice.Culture.TwoLetterISOLanguageName -ne 'zh') { throw 'Chinese voice unavailable' }
    foreach ($entry in $entries) {
        $voice.SetOutputToWaveFile($entry.path)
        $voice.Speak([string]$entry.text)
        $voice.SetOutputToNull()
    }
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    [Console]::Write($voice.Voice.Name)
} finally { $voice.Dispose() }
"""


def _voices(tracks, temp):
    jobs = [{"path": str(temp / f"voice-{track['shot']}.wav"), "text": track["sound"]["narration"]}
            for track in tracks if track["sound"]["narration"].strip()]
    if not jobs:
        raise ValueError("已选择旁白，但本版剧本中没有旁白词。")
    manifest = temp / "voices.json"
    manifest.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SPEAK],
                            env={**os.environ, "VIDEOENGINE_VOICE_JOBS": str(manifest)}, capture_output=True,
                            timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("本机中文语音合成失败：" + result.stderr.decode("utf-8", "replace")[-700:])
    return result.stdout.decode("utf-8-sig").strip()


def _soundtrack(tracks, temp):
    voice_name = _voices(tracks, temp) if tracks[0]["sound"]["mode"] == "旁白" else None
    soundtrack = temp / "sound.wav"
    with wave.open(str(soundtrack), "wb") as dest:
        dest.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for track in tracks:
            seed = int(track["source_sha256"][:12], 16)
            samples = round(track["timeline_end"] * SAMPLE_RATE) - round(track["timeline_start"] * SAMPLE_RATE)
            settings = track["sound"]
            settings.update(sample_rate=SAMPLE_RATE, generator="videoengine_procedural_v1", seed=seed)
            audio = _ambience(samples, settings["bed"], seed)
            for i, cue in enumerate(settings["cues"]):
                _effect(audio, cue, seed + i)
            if settings["narration"]:
                voice = temp / f"voice-{track['shot']}.wav"
                with wave.open(str(voice), "rb") as source:
                    seconds = source.getnframes() / source.getframerate()
                tempo = max(1, seconds / max(0.05, track["duration_seconds"] - 0.12))
                data = _ffmpeg("-i", str(voice), "-af", f"atempo={tempo:.8f}", "-ar", str(SAMPLE_RATE),
                               "-ac", "1", "-f", "s16le", "pipe:1")
                narration = array("h", data)
                for i, sample in enumerate(narration[:samples]):
                    audio[i] = max(-32768, min(32767, round(0.42 * audio[i] + 0.91 * sample)))
                settings.update(voice=voice_name, speech_tempo=tempo)
            dest.writeframes(audio.tobytes())
    return soundtrack


def _verify_output(stream, tracks):
    """Check the encoded file against the timeline, including older native sizes."""
    frames = sum(t["out_frame_exclusive"] - t["in_frame"] for t in tracks)
    if not stream or int(stream["nb_frames"]) != frames:
        raise RuntimeError("导出画格数与剪辑时间线不符。")
    width, height = tracks[0]["size"]
    if (stream.get("width"), stream.get("height")) != (width, height):
        raise RuntimeError(f"导出分辨率与原片的 {width}×{height} 不符，未发布本版。")
    return frames


def assemble_revision(plan, sources, output_dir, *, source_dir, changed_indices, **options):
    return assemble(plan, sources, output_dir, source_dir=source_dir, changed_indices=changed_indices, **options)


def assemble(plan, sources, output_dir, *, title, sound="环境声", progress=lambda message: None,
             source_dir=None, changed_indices=()):
    """Build a version in its own directory. Return filenames relative to that directory."""
    sources = [Path(source).resolve() for source in sources]
    shots = plan.get("shots", [])
    if not shots or len(sources) != len(shots):
        raise ValueError("每个分镜需要且只能绑定一个源片。")
    if sound not in {"环境声", "无声", "旁白"}:
        raise ValueError(f"不支持的音轨设置：{sound}")
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    title = title.strip()
    if not title:
        raise ValueError("缺少导出标题。")
    digests = [_sha(path) for path in sources]
    request = {"sources": digests, "shots": shots, "segments": plan.get("segments", []), "title": title,
               "sound": sound}
    retained = {}
    if source_dir is not None:
        source_dir = Path(source_dir).resolve()
        parent_path = source_dir / FILES["receipt"]
        parent = json.loads(parent_path.read_text(encoding="utf-8"))
        if len(parent["shots"]) != len(shots) or not set(changed_indices) <= set(range(1, len(shots) + 1)):
            raise ValueError("指定重拍的镜号与原版剪辑不一致。")
        retained = {t["shot"]: t for t in parent["shots"] if t["shot"] not in changed_indices}
        request["revision"] = {"parent_edit_sha256": _sha(parent_path), "changed_indices": sorted(changed_indices)}
    match = _prop_request(plan.get("prop_match"), len(shots))
    if match:
        request["prop_match"] = match
    flip = plan.get("horizontal_flip") is True
    if flip:
        request["horizontal_flip"] = True
    request_sha = hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    published = output_dir / FILES["receipt"]
    if published.is_file():
        existing = json.loads(published.read_text(encoding="utf-8"))
        if request_sha != existing["request_sha256"]:
            raise ValueError("本版粗剪已经绑定另一套源片或剪辑方案，请使用新的制作版本。")
        artifacts = list(existing["exports"].values())
        artifacts.extend(t["prop_match"]["output"] for t in existing["shots"] if t.get("prop_match"))
        if all((output_dir / asset["file"]).is_file()
               and _sha(output_dir / asset["file"]) == asset["sha256"] for asset in artifacts):
            return dict(FILES)
    progress("正在检查每镜的可用画格与切点。")
    tracks = _tracks(plan, sources, digests, output_dir, sound, retained)
    if any((t["size"], t["fps"]) != (tracks[0]["size"], tracks[0]["fps"]) for t in tracks):
        raise ValueError("重拍镜头与保留镜头的画幅或帧率不一致。")
    # Publish receipt last. Incomplete outputs from an interrupted encode can be rebuilt.
    with TemporaryDirectory(dir=output_dir, prefix=".editing-") as stage:
        temp = Path(stage)
        inputs = []
        filters = []
        intermediates = []
        for index, (path, track) in enumerate(zip(sources, tracks)):
            if track["shot"] in retained and track.get("prop_match"):
                correction = track["prop_match"].copy()
                asset = correction["output"]
                name = asset["file"]
                if Path(name).name != name or _sha(source_dir / name) != asset["sha256"]:
                    raise ValueError(f"第 {index + 1} 镜原版道具处理文件校验失败。")
                path = temp / name
                shutil.copyfile(source_dir / name, path)
                reference = source_dir / correction["reference_source"]
                correction["reference_source"] = Path(os.path.relpath(reference, output_dir)).as_posix()
                track["prop_match"] = correction
                intermediates.append(name)
            elif track["shot"] not in retained and match and track["shot"] in match["shots"]:
                from .prop_match import match_static_prop

                reference_idx = match["reference_shot"] - 1
                name = f"prop-matched-{track['shot']:02}.mp4"
                progress(f"正在以第 {reference_idx + 1} 镜为参考，统一第 {track['shot']} 镜的道具外观。")
                try:
                    result = match_static_prop(path, sources[reference_idx], temp / name, color=match["color"])
                    info = probe_video(temp / name)
                    if (not info or int(info["nb_frames"]) != track["source_frames"]
                            or [info["width"], info["height"]] != track["size"]
                            or Fraction(info["avg_frame_rate"]) != Fraction(track["fps"])):
                        raise ValueError("处理后源片的帧数、画幅或帧率与原片不符。")
                except Exception as exc:
                    raise ValueError(f"第 {track['shot']} 镜道具外观处理失败（参考第 {reference_idx + 1} 镜）：{exc}") from exc
                path = temp / name
                track["prop_match"] = {
                    "reference_shot": reference_idx + 1, "reference_frame": 0,
                    "reference_source": tracks[reference_idx]["source"],
                    "reference_source_sha256": digests[reference_idx], "color": match["color"],
                    "tracking": result, "output": {"file": name, "sha256": _sha(path)},
                }
                intermediates.append(name)
            inputs += ["-i", str(path)]
            shot_flip = track.get("horizontal_flip", flip)
            track["horizontal_flip"] = shot_flip
            if shot_flip:
                track["picture_treatment"] = "hard_cut_horizontal_flip"
            transform = "hflip," if shot_flip else ""
            filters.append(f"[{index}:v:0]trim=start_frame={track['in_frame']}:end_frame={track['out_frame_exclusive']},"
                           f"setpts=PTS-STARTPTS,{transform}setsar=1[v{index}]")
        filters.append("".join(f"[v{i}]" for i in range(len(tracks))) + f"concat=n={len(tracks)}:v=1:a=0[out]")
        audio_args = ["-an"]
        if sound != "无声":
            progress("正在制作本地音轨并对齐分镜声音。")
            inputs += ["-i", str(_soundtrack(tracks, temp))]
            audio_args = ["-map", f"{len(tracks)}:a:0", "-c:a", "aac", "-b:a", "96k"]
        progress("正在输出粗剪、封面和标题。")
        _ffmpeg(*inputs, "-filter_complex", ";".join(filters), "-map", "[out]", "-c:v", "libx264", "-crf", "17",
                "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", tracks[0]["fps"], *audio_args,
                "-metadata", f"title={title}", "-movflags", "+faststart", str(temp / FILES["video"]))
        video = temp / FILES["video"]
        expected = _verify_output(probe_video(video), tracks)
        _ffmpeg("-i", str(video), "-ss", str(min(0.5, tracks[0]["duration_seconds"] / 2)),
                "-frames:v", "1", "-q:v", "2", str(temp / FILES["cover"]))
        (temp / FILES["title"]).write_text(title + "\n", encoding="utf-8")
        assets = {role: {"file": FILES[role], "sha256": _sha(temp / FILES[role])}
                  for role in ("video", "cover", "title")}
        receipt = {"request_sha256": request_sha, "title": title, "shots": tracks, "horizontal_flip": flip,
                   "duration_seconds": tracks[-1]["timeline_end"],
                   "output_frames": expected, "sound_mode": sound, "exports": assets}
        if match:
            receipt["prop_match"] = match
        if source_dir is not None:
            receipt["revision"] = request["revision"]
        (temp / FILES["receipt"]).write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        for name in [*intermediates, *FILES.values()]:
            (temp / name).replace(output_dir / name)
    return dict(FILES)
