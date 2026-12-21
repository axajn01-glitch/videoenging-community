"""Render an immutable, frame-accurate rolling cut from a registered rough cut."""

from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from . import edit_clock
from .editing import FILES, _ffmpeg, _movie_metadata, _run, _sha, _verify_output


_BASE = "mix-base.m4a"
_LOCAL = ["-protocol_whitelist", "file", "-f", "mov"]


def _rate(track):
    try:
        fps = Fraction(str(track.get("fps")))
    except (ZeroDivisionError, ValueError) as exc:
        raise ValueError("镜头帧率无效。") from exc
    if not 0 < fps <= 120:
        raise ValueError("镜头帧率超出支持范围。")
    return fps


def _check_time(record, key, frame, fps):
    if key in record:
        seconds = record[key]
        if type(seconds) not in (int, float) or not abs(seconds * fps - frame) < .001:
            raise ValueError("剪辑时间线与取用画格不符。")


def _visible_action(track):
    """Inclusive source frames already showing a measured action in this cut."""
    event = track.get("action_event")
    if event is None or event == {}:
        return None
    if not isinstance(event, dict):
        raise ValueError("动作保护帧记录不正确。")
    last = event.get("end_frame")
    first = event.get("start_frame", last)
    contact = event.get("contact_frame")
    confidence = event.get("confidence", 1)
    if (type(first) is not int or type(last) is not int or not 0 <= first <= last < track["source_frames"]
            or (contact is not None and (type(contact) is not int or not first <= contact <= last))
            or type(confidence) not in (int, float) or not 0 <= confidence <= 1):
        raise ValueError("动作保护帧记录不正确。")
    # A timing constraint may have already excluded part of a long action.
    # Keep what was actually selected; don't force the user to lengthen it.
    first = max(first, track["in_frame"])
    last = min(last, track["out_frame_exclusive"] - 1)
    return (first, last) if first <= last and confidence else None


def limits(edit, pair):
    """Inclusive offset bounds. Positive offsets extend the outgoing shot."""
    tracks = edit.get("shots") if isinstance(edit, dict) else None
    if not isinstance(tracks, list) or type(pair) is not int or not 0 <= pair < len(tracks) - 1:
        raise ValueError("请选择本版相邻的两个镜头。")
    if not all(isinstance(t, dict) for t in tracks):
        raise ValueError("缺少有效的剪辑记录。")
    fps = _rate(tracks[0])
    cursor = 0
    for index, track in enumerate(tracks):
        start, end, total = (track.get(k) for k in ("in_frame", "out_frame_exclusive", "source_frames"))
        if (any(type(n) is not int for n in (start, end, total, track.get("shot")))
                or track["shot"] != index + 1 or not 0 <= start < end <= total):
            raise ValueError("镜号或源片取用范围无效。")
        flip = track.get("horizontal_flip", edit.get("horizontal_flip", False))
        treatment = "hard_cut_horizontal_flip" if flip else "hard_cut_original_framing"
        count = edit_clock.length(track)
        if (_rate(track) != fps
                or type(flip) is not bool or track.get("picture_treatment", treatment) != treatment):
            raise ValueError("请核对镜像、帧率与逐帧取用依据。")
        _check_time(track, "timeline_start", cursor, fps)
        _check_time(track, "in_seconds", start, fps)
        _check_time(track, "out_seconds", end, fps)
        _check_time(track, "duration_seconds", count, fps)
        cursor += count
        _check_time(track, "timeline_end", cursor, fps)
        if index == pair:
            boundary = cursor
            # Don't reintroduce a tail the automatic cutter excluded as blended.
            blend = track.get("terminal_blend", {})
            if not isinstance(blend, dict):
                raise ValueError("前镜的有效收尾范围无效。")
            tail = blend.get("first_excluded_frame", total)
            if type(tail) is not int or not end <= tail <= total:
                raise ValueError("前镜的有效收尾范围无效。")
            minimum, maximum = 1 - count, tail - end
            action = _visible_action(track)
            if action:
                # Keep the first displayed frame at or beyond the protected ending.
                floor = next(j for j, n in enumerate(edit_clock.selected(track)) if n >= action[1])
                minimum = max(minimum, floor + 1 - count)
        if index == pair + 1:
            opening = track.get("opening_check", {})
            if not isinstance(opening, dict):
                raise ValueError("后镜的有效开场范围无效。")
            latest = opening.get("latest_start_with_opening", end - 1)
            if type(latest) is not int or not start <= latest < total:
                raise ValueError("后镜的有效开场范围无效。")
            action = _visible_action(track)
            if action:
                latest = min(latest, action[0])
            minimum = max(minimum, -start)
            top = (sum(n <= latest for n in track["frame_map"])-1
                   if "frame_map" in track else min(latest-start,count-1))
            maximum = min(maximum, count-1, top)
    _check_time(edit, "duration_seconds", cursor, fps)
    if edit.get("output_frames", cursor) != cursor:
        raise ValueError("成片总帧数与剪辑记录不符。")
    return dict(minimum=minimum, maximum=maximum, cut_frame=boundary,
                fps=float(fps), seconds=float(cursor / fps))


def _move(tracks, pair, offset, boundary, fps):
    """Keep audio in place, including transients that cross the new picture cut."""
    if not offset:
        return
    left, right = tracks[pair:pair + 2]
    cues = []
    for track in (left, right):
        for cue in track["sound"]["cues"]:
            cues.append((track["timeline_start"] + cue["at_seconds"], track["shot"], cue))
        track["sound"]["cues"] = []
        track["selection"] = "manual_rolling_cut"
    a, b = list(edit_clock.selected(left)), list(edit_clock.selected(right))
    if offset > 0:
        a.extend(range(a[-1]+1,a[-1]+1+offset))
        b = b[offset:]
    else:
        a = a[:offset]
        b = list(range(b[0]+offset,b[0]))+b
    edit_clock.refresh(left,a)
    edit_clock.refresh(right,b)
    left["out_seconds"] = float(left["out_frame_exclusive"] / fps)
    right["in_seconds"] = float(right["in_frame"] / fps)
    left["timeline_end"] = right["timeline_start"] = float((boundary + offset) / fps)
    for track in (left, right):
        track["duration_seconds"] = float(edit_clock.length(track) / fps)
    for at, number, cue in cues:
        target = left if at < right["timeline_start"] - 1e-6 else right
        cue.setdefault("origin_shot", number)
        cue["at_seconds"] = max(0, round(at - target["timeline_start"], 6))
        if "display_frame" in cue:
            cue["display_frame"] = round(cue["at_seconds"]*fps)
        target["sound"]["cues"].append(cue)


def _sidecar(parent, asset, name):
    path = parent / name
    if (not isinstance(asset, dict) or asset.get("file") != name or path.is_symlink()
            or not path.is_file() or _sha(path) != asset.get("sha256")):
        raise ValueError("原版中间文件缺失或校验失败。")
    return path


def _probe(path, track, frames):
    # Check what actually decodes, including both handles, not just container headers.
    streams = json.loads(_run([
        "ffprobe", "-v", "error", *_LOCAL, "-count_frames", "-show_entries",
        "stream=codec_type,width,height,nb_frames,nb_read_frames,r_frame_rate,avg_frame_rate,start_time,duration,channels",
        "-of", "json", str(path)]))["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if (not video or [video.get("width"), video.get("height")] != track["size"]
            or video.get("nb_read_frames") != str(frames) or float(video.get("start_time", -1)) != 0
            or _rate({"fps": video.get("r_frame_rate")}) != _rate(track)
            or _rate({"fps": video.get("avg_frame_rate")}) != _rate(track)):
        raise ValueError("源片或成片的画幅、帧率、可解码帧数与剪辑记录不符。")
    return video, next((s for s in streams if s["codec_type"] == "audio"), None)


def _checked_audio(audio, expected, seconds):
    if ((audio is not None) != expected or audio and
            (not 0 < audio.get("channels", 0) <= 2 or int(audio.get("nb_read_frames", 0)) <= 0
             or not abs(float(audio.get("start_time", -1))) <= .002
             or not abs(float(audio.get("duration", -1)) - seconds) <= .045)):
        raise ValueError("成片音轨与剪辑记录不符。")


def _video(temp, parent, dest, sources, tracks, flip, rebuild):
    inputs, graph = [], []
    for i, (source, track) in enumerate(zip(sources, tracks)):
        if (source.is_symlink() or not source.is_file() or _sha(source) != track["source_sha256"]
                or track["size"] != tracks[0]["size"]):
            raise ValueError(f"第 {i + 1} 镜的绑定源片或画幅不符。")
        _probe(source, track, track["source_frames"])
        track["source"] = Path(os.path.relpath(source, dest)).as_posix()
        match = track.get("prop_match")
        if match:
            name = f"prop-matched-{i+1:02}.mp4"
            src = _sidecar(parent, match["output"], name)
            ref = match["reference_shot"]
            if (type(ref) is not int or not 1 <= ref <= len(sources)
                    or tracks[ref-1]["source_sha256"] != match["reference_source_sha256"]):
                raise ValueError("原版道具参考镜已变更，请核对来源。")
            match["reference_source"] = Path(os.path.relpath(sources[ref-1], dest)).as_posix()
            source = temp / name
            shutil.copyfile(src, source)
            _probe(source, track, track["source_frames"])
        inputs += [*_LOCAL, "-i", str(source)]
        track.setdefault("horizontal_flip",flip)
        graph.append(edit_clock.ffmpeg_filter(i,track))
    if not rebuild:
        return [], [], ["-map", "0:v:0", "-c:v", "copy"]
    # Rebuild PTS from frame indices even if a one-frame segment has no inferred duration.
    fps = _rate(tracks[0])
    graph.append("".join(f"[v{i}]" for i in range(len(tracks))) +
                 f"concat=n={len(tracks)}:v=1:a=0,settb=expr={fps.denominator}/{fps.numerator},setpts=N[out]")
    return inputs, graph, ["-map", "[out]", "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                           "-pix_fmt", "yuv420p", "-r", str(fps), "-fps_mode", "cfr"]


def _audio(temp, original, edit, has_audio, music, gain, idx, graph):
    """Keep a lossless copy of the original audio stream for later music replacement."""
    mix = edit.get("music_mix")
    base = temp / _BASE
    if mix and mix["base_audio"] is not None:
        shutil.copyfile(_sidecar(original.parent, mix["base_audio"], _BASE), base)
    if music is None:
        if not has_audio:
            return [], ["-an"]
        return [*_LOCAL, "-i", str(original)], ["-map", f"{idx}:a:0", "-c:a", "copy"]
    if not music.is_file() or music.is_symlink():
        raise ValueError("未找到已绑定的本地配乐。")
    if not mix and has_audio:
        _ffmpeg(*_LOCAL, "-i", str(original), "-map", "0:a:0", "-c:a", "copy", str(base))
    base_asset = dict(file=_BASE, sha256=_sha(base)) if base.exists() else None
    edit["music_mix"] = dict(gain=gain, music_sha256=_sha(music), base_audio=base_asset)
    samples = round(edit["duration_seconds"] * 48000)
    trim = (f"aresample=48000,aformat=channel_layouts=stereo,apad=whole_len={samples},"
            f"atrim=end_sample={samples},asetpts=N/SR/TB")
    inputs = ["-protocol_whitelist", "file", "-f", "wav", "-i", str(music)]
    graph.append(f"[{idx}:a:0]{trim},volume={gain}[music]")
    mix_in = "[music]"
    if base_asset:
        inputs += [*_LOCAL, "-i", str(base)]
        # Match the browser's dual-mono playback. FFmpeg's automatic upmix lowers
        # the voice and room tone by 3 dB even beyond the end of a short score.
        channels = int(_run(["ffprobe", "-v", "error", *_LOCAL, "-select_streams", "a:0",
                             "-show_entries", "stream=channels", "-of", "csv=p=0", str(base)]))
        upmix = "pan=stereo|c0=c0|c1=c0," if channels == 1 else ""
        graph.append(f"[{idx+1}:a:0]{upmix}{trim}[original]")
        mix_in = "[original][music]amix=inputs=2:normalize=0:duration=first,"
    graph.append(f"{mix_in}alimiter=limit=.97:level=0:latency=1,atrim=end_sample={samples}[sound]")
    return inputs, ["-map", "[sound]", "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000"]


def render(edit, sources, output_dir, *, pair, offset, original, music=None, gain=0.35, window=None):
    """Return editing.FILES for a separate candidate. No supplied receipt paths are followed."""
    bounds = limits(edit, pair)
    if window is not None and (offset or music is not None):
        raise ValueError("滑移和跨版试排保留原切点与原声，请分开调整。")
    if type(offset) is not int or not bounds["minimum"] <= offset <= bounds["maximum"]:
        raise ValueError("切点超出可用余帧范围。")
    if type(gain) not in (int, float) or not 0 <= gain <= 1:
        raise ValueError("配乐音量必须在 0 至 1 之间。")
    if not offset and music is None and window is None:
        raise ValueError("请选择一个新切点或添加配乐。")
    dest, original = Path(output_dir).absolute(), Path(original).absolute()
    sources = [Path(p).absolute() for p in sources]
    if music is not None:
        music = Path(music).absolute()
    if dest.is_symlink() or dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError("请使用空白的新版本目录。")
    if len(sources) != len(edit["shots"]):
        raise ValueError("源片数量与剪辑记录不符。")
    parent_edit = original.parent / FILES["receipt"]
    if (original.is_symlink() or parent_edit.is_symlink() or not parent_edit.is_file()
            or not original.is_file() or _sha(original) != edit["exports"]["video"]["sha256"]
            or json.loads(parent_edit.read_bytes()) != edit):
        raise ValueError("原版成片或剪辑回执校验失败。")
    result = deepcopy(edit)
    tracks = result["shots"]
    title = result["title"]
    if not isinstance(title, str) or not title.strip() or "\x00" in title:
        raise ValueError("原版标题无效。")
    video, audio = _probe(original, tracks[0], edit["output_frames"])
    _verify_output(video, tracks)
    _checked_audio(audio, edit["sound_mode"] != "无声" or bool(edit.get("music_mix")), bounds["seconds"])
    fps = _rate(tracks[0])
    if window is not None:
        from . import slip_cut
        result["rolling_cut"] = slip_cut.apply(result, **window)
        changed = [window["shot"]]
    else:
        _move(tracks, pair, offset, bounds["cut_frame"], fps)
        changed = [pair+1, pair+2] if offset else []
        result["rolling_cut"] = dict(left=pair+1, right=pair+2, offset_frames=offset,
                                     old_cut_frame=bounds["cut_frame"], new_cut_frame=bounds["cut_frame"] + offset,
                                     audio_locked_to_timeline=True)
    if changed:
        # Manual edits keep absolute sound positions; don't show obsolete automatic verdicts.
        result.pop("transitions",None)
        for i in changed:
            tracks[i-1].pop("alignment",None)
    result["revision"] = dict(parent_edit_sha256=_sha(parent_edit), changed_indices=changed)
    dest.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest, prefix=".roll-") as stage:
        temp = Path(stage)
        inputs, graph, video_args = _video(temp, original.parent, dest, sources, tracks,
                                          result.get("horizontal_flip", False), bool(changed))
        if not changed:
            inputs = [*_LOCAL, "-i", str(original)]
        audio_inputs, audio_args = _audio(temp, original, result, audio is not None, music, gain,
                                          len(tracks) if changed else 1, graph)
        filters = ["-filter_complex", ";".join(graph)] if graph else []
        movie = temp / FILES["video"]
        _ffmpeg("-xerror", *inputs, *audio_inputs, *filters, *video_args, *audio_args,
                *_movie_metadata(title), "-movflags", "+faststart", str(movie))
        video, audio = _probe(movie, tracks[0], result["output_frames"])
        _verify_output(video, tracks)
        _checked_audio(audio, result["sound_mode"] != "无声" or bool(result.get("music_mix")), bounds["seconds"])
        cover = temp / FILES["cover"]
        if 1 not in changed:
            shutil.copyfile(_sidecar(original.parent, edit["exports"]["cover"], FILES["cover"]), cover)
        else:
            first_count = edit_clock.length(tracks[0])
            at = min(round(fps / 2), first_count // 2)
            _ffmpeg(*_LOCAL, "-i", str(movie), "-vf", f"select='eq(n,{at})'",
                    "-frames:v", "1", "-q:v", "2", str(cover))
        (temp / FILES["title"]).write_text(title + "\n", encoding="utf-8")
        result["exports"] = {
            role: dict(file=FILES[role], sha256=_sha(temp / FILES[role])) for role in ("video", "cover", "title")
        }
        request = {k: result.get(k) for k in ("revision", "rolling_cut", "music_mix")}
        result["request_sha256"] = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        receipt = temp / FILES["receipt"]
        receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        for item in sorted(temp.iterdir(), key=lambda p: p == receipt):
            with item.open("rb") as src, (dest / item.name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
    return dict(FILES)
