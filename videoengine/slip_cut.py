"""Fixed shot windows: move source handles or use the same slot from a verified film."""

from copy import deepcopy
from fractions import Fraction

from . import edit_clock, rolling_cut


def limits(edit, shot):
    """Shot numbers are one-based; all frame intervals are half-open."""
    tracks = edit.get("shots") if isinstance(edit, dict) else None
    if not isinstance(tracks, list) or type(shot) is not int or not 1 <= shot <= len(tracks):
        raise ValueError("请选择当前版本中可核实的镜头。")
    base = rolling_cut.limits(edit, min(shot - 1, len(tracks) - 2))
    t = tracks[shot - 1]
    if t.get("prop_match"):
        raise ValueError("道具校正镜头仅支持画面检查。")
    start, stop, total = t["in_frame"], t["out_frame_exclusive"], t["source_frames"]
    blend, opening = t.get("terminal_blend", {}), t.get("opening_check", {})
    if not isinstance(blend, dict) or not isinstance(opening, dict):
        raise ValueError("源片开场或尾帧范围无效。")
    tail = blend.get("first_excluded_frame", total)
    latest = opening.get("latest_start_with_opening", total - 1)
    if type(tail) is not int or not stop <= tail <= total or type(latest) is not int or not start <= latest < total:
        raise ValueError("原取用区间与受保护的开场或尾帧不符。")
    first = sum(edit_clock.length(x) for x in tracks[:shot - 1])
    minimum, maximum = -start, min(tail - stop, latest - start)
    action = rolling_cut._visible_action(t)
    if action:
        minimum = max(minimum, action[1] + 1 - stop)
        maximum = min(maximum, action[0] - start)
    if "frame_map" in t:
        # A fitted shot already consumes both protected edges. Use the original
        # timeline for playback and never preview it as a 1:1 source clip.
        minimum = maximum = 0
    return dict(shot=shot, minimum=minimum, maximum=maximum, fps=base["fps"],
                seconds=base["seconds"], start_frame=first, end_frame=first+edit_clock.length(t),
                take_in=start, take_out=stop, source_frames=total, size=t["size"],
                flip=t.get("horizontal_flip", edit.get("horizontal_flip", False)))


def selection(edit, shot, donor=None):
    """Only exchange matching slots. No retiming, fill frames or implicit reframing."""
    base = limits(edit, shot)
    if donor is None:
        return base
    other = limits(donor, shot)
    if (len(edit["shots"]) != len(donor["shots"])
            or any(base[k] != other[k] for k in ("start_frame", "end_frame", "size", "fps"))
            or Fraction(str(edit["shots"][shot-1]["fps"])) != Fraction(str(donor["shots"][shot-1]["fps"]))):
        raise ValueError("两版镜序、画幅、帧率或本镜起止时间不同，不能直接组合。")
    if (edit["shots"][shot-1]["source_sha256"] == donor["shots"][shot-1]["source_sha256"]
            and edit["shots"][shot-1].get("frame_map") == donor["shots"][shot-1].get("frame_map")
            and all(base[key] == other[key] for key in ("take_in", "take_out", "flip"))):
        raise ValueError("这个版本的本镜与采用版画面相同。请另选来源。")
    return dict(other, minimum=0, maximum=0, seconds=base["seconds"])


def apply(edit, shot, offset, *, donor=None, sources):
    """Work on a copy. Retain the adopted soundtrack, including its cues and mix."""
    frame = selection(edit, shot, donor)
    if type(offset) is not int or not frame["minimum"] <= offset <= frame["maximum"]:
        raise ValueError("滑移超出可用源片范围，未补帧。")
    if donor is None and not offset:
        raise ValueError("请先在余帧范围内调整选段。")
    pos = shot - 1
    current = edit["shots"][pos]
    new = deepcopy((donor or edit)["shots"][pos])
    fps = Fraction(str(new["fps"]))
    start, stop = frame["take_in"] + offset, frame["take_out"] + offset
    kind = "assembly" if donor else "slip"
    new.update(in_frame=start, out_frame_exclusive=stop, in_seconds=float(start/fps), out_seconds=float(stop/fps),
               horizontal_flip=frame["flip"], selection=kind)
    for key in ("timeline_start", "timeline_end", "duration_seconds"):
        new[key] = current[key]
    new["sound"] = deepcopy(current["sound"])
    if len(sources) != len(edit["shots"]) or any(
            r["shot"] != i or r["source_sha256"] != (new if i == shot else t)["source_sha256"]
            for i, (r, t) in enumerate(zip(sources, edit["shots"]), 1)):
        raise ValueError("试排的逐镜来源与当前选段不符。")
    # The measured event belongs to the chosen picture in source coordinates.
    # The retained soundtrack, including old planned cues, has its own clock.
    event = new.get("action_event") or {}
    for cue in new["sound"].get("cues", []):
        if "source_frame" in cue or (event.get("contact_frame") is not None and cue.get("kind") == event.get("kind")):
            cue.pop("source_frame", None)
            cue["timing"] = "manual_edit_locked_audio"
            cue["needs_review"] = True
    edit["shots"][pos] = new
    return dict(kind=kind, shot=shot, offset_frames=offset, sources=sources,
                original_range=[current["in_frame"], current["out_frame_exclusive"]], selected_range=[start, stop],
                timeline_range=[frame["start_frame"], frame["end_frame"]], audio_locked_to_timeline=True,
                review_pairs=[p for p in (shot-1, shot) if 0 < p < len(sources)])
