'''Keep the selected source frames, playback clock and cue positions in one coordinate system.'''
from bisect import bisect_left
from fractions import Fraction
import math


def length(track):
    '''An interval is in original shot coordinates; the mapping is in display order.'''
    start, stop = track["in_frame"], track["out_frame_exclusive"]
    speed = track.get("speed", 1)
    if type(speed) not in (int, float) or not math.isfinite(speed):
        raise ValueError("剪辑速度记录无效。")
    if "frame_map" not in track:
        if speed != 1:
            raise ValueError("缺少变速镜头的逐帧来源。")
        return stop-start
    frames = track["frame_map"]
    if (not isinstance(frames, list) or not 2 <= len(frames) <= stop-start
            or not 0 <= start < stop <= track["source_frames"]
            or any(type(x) is not int for x in frames)
            or frames[0] != start or frames[-1] != stop-1
            or any(b-a not in (1,2) for a,b in zip(frames,frames[1:]))
            or not math.isclose(speed, (stop-start)/len(frames), abs_tol=1e-6)):
        raise ValueError("逐帧来源或选段边界不一致，请核对剪辑回执。")
    return len(frames)


def selected(track):
    length(track)
    return track.get("frame_map") or range(track["in_frame"],track["out_frame_exclusive"])


def map_frames(first, stop, count, contact=None):
    '''Retain both ends and pin a measured transient to an actual display frame.'''
    span = stop-first
    if count < 2 or not count <= span <= 2*count-1:
        raise ValueError("当前源片没有足够的有效帧，或需要过度加速。")
    frames = [first+round(i*(span-1)/(count-1)) for i in range(count)]
    if contact is not None and contact not in frames:
        if not first < contact < stop-1:
            raise ValueError("动作落点不在有效源片内。")
        # Keep the nearest of the two neighbours. Do not manufacture a new image.
        pos = bisect_left(frames, contact)
        options = [j for j in (pos-1,pos) if 0 < j < count-1
                   and contact-frames[j-1] <= 2 and frames[j+1]-contact <= 2]
        if not options:
            raise ValueError("无法在保持首尾的同时保留该动作落点。")
        frames[min(options,key=lambda j:abs(j-(contact-first)*(count-1)/(span-1)))] = contact
    return frames


def ffmpeg_filter(i, track):
    '''Use only original pictures, in order. Reset timestamps before concatenation.'''
    frames = selected(track)
    start, end = track["in_frame"], track["out_frame_exclusive"]
    chain = f"[{i}:v:0]trim=start_frame={start}:end_frame={end},"
    if "frame_map" in track:
        # The keep list may be long. Encode only gaps, relative to the trimmed start.
        gaps = [b-1-start for a,b in zip(frames,frames[1:]) if b-a==2]
        if gaps:
            chain += "select='not(" + "+".join(f"eq(n,{k})" for k in gaps) + ")',"
        fps = Fraction(str(track["fps"]))
        chain += f"settb=expr={fps.denominator}/{fps.numerator},setpts=N,"
    else:
        chain += "setpts=PTS-STARTPTS,"
    if track.get("horizontal_flip"):
        chain += "hflip,"
    return chain+f"setsar=1[v{i}]"


def refresh(track, frames):
    '''Manual rolling cuts may extend into real handles or trim mapped frames.'''
    track["in_frame"],track["out_frame_exclusive"] = frames[0],frames[-1]+1
    span = frames[-1]-frames[0]+1
    track["speed"] = span/len(frames)
    if len(frames)==span:
        track.pop("frame_map",None)
    else:
        track["frame_map"]=frames
    length(track)
