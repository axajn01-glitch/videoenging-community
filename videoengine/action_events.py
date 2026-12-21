"""Measure action events in complete source clips, in absolute zero-based frames."""

import math
import re
from pathlib import Path

import av
import numpy as np
from scipy import ndimage

from .prop_match import COLOR_NAMES, HUES, _colors
from .visual_match import _shift


_COLORS = {**COLOR_NAMES, "白": "white", "黑": "black"}
_CUP = r"(?:杯|mug\b|cup\b)"
_RETURN = r"放回|放下|搁回|放到|放在|落回|落桌|着桌|落杯|放置|(?:set|put|place)\w*.{0,24}(?:down|back)"
_FINISH = _RETURN + r"|松手|松开|离开|走出|出画|关上|合上|停下|停住|\b(?:stop|release|exit|leave|close)\w*"


def _color(text):
    # Restrict the hue to the noun phrase. Her blue shirt is not the white mug.
    text = text.casefold()
    zh = re.search(r"([红橙黄绿蓝紫白黑])(?:色|的|带柄|有柄|搪瓷|陶瓷|咖啡|茶|水|马克|玻璃|瓷|小|大)*杯", text)
    if zh:
        return _COLORS[zh[1]]
    en = re.search(r"\b(white|black|" + "|".join(HUES) + r")\s+(?:\w+\s+){0,3}" + _CUP, text)
    if en:
        return en[1]
    return None


def _components(rgb, color):
    if color in {"white", "black", "chromatic"}:
        r, g, b = rgb.transpose(2, 0, 1)
        hi = np.maximum(np.maximum(r, g), b)
        lo = np.minimum(np.minimum(r, g), b)
        if color == "white":
            mask = (hi >= 140) & (hi - lo <= hi * .34)
        elif color == "black":
            mask = hi < 55
        else:
            mask = hi - lo > 110
    else:
        mask, _ = _colors(rgb, color)
    labels, _ = ndimage.label(mask)
    areas = np.bincount(labels.ravel())
    height, width = mask.shape
    boxes = []
    for label, slices in enumerate(ndimage.find_objects(labels), 1):
        if slices is None or areas[label] < 14:
            continue
        y, x = slices
        w, h = x.stop - x.start, y.stop - y.start
        if (min(w, h) < 3 or not .28 < w / h < 2.4 or max(w/width, h/height) > .5
                or areas[label] < .32*w*h or x.start == 0 or y.start == 0
                or x.stop == width or y.stop == height):
            continue
        # Suppress isolated bright pixels and narrow vertical reflections at the base.
        rows = np.flatnonzero(np.sum(labels[slices] == label, axis=1) >= max(2, .3*w))
        if rows.size >= h/2:
            boxes.append((int(areas[label]), (x.start, y.start+int(rows[0]), x.stop, y.start+int(rows[-1])+1)))
    return [box for _, box in sorted(boxes, reverse=True)[:16]]


def prop_boxes(rgb, description):
    """Candidate colour regions in input pixels (left, top, right, bottom exclusive)."""
    color = _color(description)
    return _components(np.asarray(rgb), color) if color else []


def _follow(boxes, seed, fps):
    # Follow backwards from the put-down pose. No interpolation through an occlusion.
    path = [seed]
    for options in reversed(boxes[:-1]):
        x, y, r, b = path[-1]
        w, h = r-x, b-y
        candidates = []
        for box in options:
            x1, y1, r1, b1 = box
            ratio = (b1-y1)/h
            distance = math.hypot((x1+r1-x-r)/2, b1-b)
            if .55 <= ratio <= 1.85 and distance <= max(3, max(h,w)*min(1.5, 12/fps)):
                candidates.append((distance/h + abs(1-ratio), box))
        if not candidates:
            return None
        candidates.sort()
        if len(candidates) > 1 and candidates[1][0]-candidates[0][0] < .12:
            return None
        path.append(candidates[0][1])
    return path[::-1]


def _return(path, fps, color, extent):
    """Look for one lift, a sustained descent, then a stationary supported base."""
    points = np.asarray(path)
    heights = points[:, 3] - points[:, 1]
    height = float(np.median(heights))
    if heights.min() < .55*height or heights.max() > 1.6*height:
        return None
    bottom = ndimage.median_filter(points[:, 3], size=3, mode="nearest")
    hold = max(3, round(.17*fps))
    opening, final = (float(np.median(seg)) for seg in (bottom[:hold], bottom[-hold:]))
    peak = int(np.argmin(bottom))
    lift = min(opening, final) - float(bottom[peak])
    if (peak < hold or peak >= len(bottom)-hold or lift < max(3, height*.22)
            or abs(opening-final) > max(1.5, .28*height)):
        return None

    # A foreground object replacing the cup, or two separate lifts, will
    # normally break the continuity of the track or its direction of travel.
    travel = np.abs(np.diff(bottom)).sum()
    consistency = (opening + final - 2 * bottom[peak])/max(1, travel)
    tolerance = max(1., min(2., .07*lift, .08*height))
    if consistency < .65 or np.ptp(bottom[-hold:]) > tolerance:
        return None
    # Estimate the resting edge across the near-floor plateau, not just
    # the final few rows. This tolerates small changes in lighting or
    # compression after the fingers leave the object.
    moving = np.flatnonzero(np.abs(bottom-final) > 2*tolerance)
    if not len(moving):
        return None
    tail_start = max(int(moving[-1])+1, len(bottom)-max(hold, round(.6*fps)))
    plateau = bottom[tail_start:]
    final = float(np.median(plateau))
    moving = np.flatnonzero(np.abs(bottom-final) > tolerance)
    if not len(moving):
        return None
    first = int(moving[-1])+1
    contact = next((i for i in range(first, len(bottom)-hold+1)
                    if abs(bottom[i] - np.median(bottom[i:i+hold])) < .7), None)
    if contact is None or contact-peak < max(2, round(.12*fps)):
        return None
    ascent = np.flatnonzero(opening - bottom[:peak+1] >= max(1.1, .10*lift))
    start = int(ascent[0])
    if start < 1 or peak-start < 2:
        return None
    x, y = extent
    def full(box):
        return [round(value*scale) for value, scale in zip(box, (x, y, x, y))]
    # This is a trajectory consistency score, not a probability of recognition.
    return dict(kind="cup", method="tracked_base_full_source", start_frame=start,
                contact_frame=contact, end_frame=min(contact+hold, len(bottom)-1),
                confidence=round(float(min(1., consistency)), 3),
                evidence=dict(color=color, observed_frames=len(bottom), peak_frame=peak,
                              settled_frames=len(bottom)-contact, lift_pixels=round(lift*y, 2),
                              required_hold=hold, tolerance_px=round(tolerance*y, 2),
                              rest_y_px=round(final*y, 2),
                              opening_box=full(path[0]), peak_box=full(path[peak]),
                              contact_box=full(path[contact]), closing_box=full(path[-1])))


def _activity(levels, fps):
    """Locate the last sustained moving region and its quiet tail, not a contact sound."""
    signal = np.asarray(levels)
    hold = max(3, round(.20*fps))
    quiet = float(np.percentile(signal, 25))
    high = float(np.percentile(signal, 90))
    if high < max(6., 3*quiet):
        return None
    active = np.flatnonzero(ndimage.median_filter(signal, 3, mode="nearest") >= max(3., high*.20, 2*quiet))
    if len(active) < hold:
        return None
    first, last = int(active[0]), int(active[-1])
    if len(signal)-1-last < hold or first >= last:
        return None
    return dict(kind="motion", method="sustained_local_motion", start_frame=first,
                contact_frame=None, end_frame=last+hold,
                confidence=round(1-quiet/high, 3),
                evidence=dict(last_motion_frame=last, settled_frames=len(signal)-1-last))


def observe(path, shot, fps, source_frames, prop=""):
    """Measure the full untrimmed shot. The inclusive result uses source frame numbers.

    No event means that the visual evidence is inconclusive, never that the
    action definitely did not happen. This function never shifts sound cues.
    """
    fps = float(fps)
    if not math.isfinite(fps) or fps <= 0 or source_frames < 8:
        return None
    intent = " ".join(str(shot.get(k) or "") for k in ("confirmed_shot", "action", "end_state", "motion_prompt"))
    intent += " " + " ".join(shot.get("motion_beats") or [])
    # A negative instruction or ambiguous camera motion must not create a sync point.
    if re.search(r"(?:禁止|不要|取消|避免|没(?:有)?|不能|别|不|从未|\b(?:not|never|without)\b)[^。，！？,;.\n]{0,12}(?:" +
                 _FINISH + r")", intent, re.I):
        return None
    cue = any(c.get("kind") == "cup" for c in shot.get("sound_cues", []))
    cup = (cue or re.search(_CUP, intent, re.I)) and re.search(_RETURN, intent, re.I)
    color = _color((prop or "") + " " + intent) if cup else None
    if not re.search(_FINISH, intent, re.I):
        return None

    # When the cue lacks a colour, a single full trajectory must survive across
    # all colour families. Never decide between two moving props by brightness.
    colors = [color] if color else (["white", "black", "chromatic"] if cup else [])
    tracks, levels = {tone: [] for tone in colors}, [0.]
    rgb_scale = av.video.reformatter.VideoReformatter()
    luma_scale = av.video.reformatter.VideoReformatter()
    with Path(path).open("rb") as source, av.open(source, format="mov") as clip:
        if not clip.streams.video:
            return None
        stream = clip.streams.video[0]
        if not stream.average_rate or abs(float(stream.average_rate)-fps) > .01:
            return None
        width, height = stream.width, stream.height
        # Preserve small base-height differences until the resolution used
        # for production. A 2-pixel change can collapse into the same row
        # after aggressive subsampling, moving a cue one full frame early.
        scale = min(1., 640 / max(width, height))
        w, h = round(width*scale), round(height*scale)
        if min(w,h) < 16:
            return None
        for i, frame in enumerate(clip.decode(video=0)):
            if i >= source_frames or frame.width != width or frame.height != height:
                return None
            if tracks:
                rgb = rgb_scale.reformat(frame, width=w, height=h, format="rgb24").to_ndarray()
                for tone in list(tracks):
                    detections = _components(rgb, tone)
                    if detections:
                        tracks[tone].append(detections)
                    else:
                        del tracks[tone]  # Occluded or no continuous candidate.
                if not tracks:
                    return None
            gray = luma_scale.reformat(frame, width=64, height=48, format="gray").to_ndarray().astype(np.float32)
            if i:
                change = gray-previous
                local = np.abs(change-np.median(change))
                # Reject large camera movement across the background. Median
                # subtraction keeps exposure changes from driving this check.
                background = gray-initial
                changed = (np.abs(background-np.median(background)) > 8).mean()
                if (local > 32).mean() > .35 or changed > .40 or (changed > .2 and _shift(initial, gray)):
                    return None
                cells = local.reshape(12, 4, 16, 4).mean(axis=(1,3))
                levels.append(float(cells.max()-np.median(cells)))
            else:
                initial = gray
            previous = gray
    if len(levels) != source_frames:
        return None
    if tracks:
        events = []
        for tone, boxes in tracks.items():
            for seed in boxes[-1]:
                trajectory = _follow(boxes, seed, fps)
                if trajectory:
                    event = _return(trajectory, fps, tone, (width/w, height/h))
                    if event:
                        event["evidence"]["explicit_color"] = bool(color)
                        events.append(event)
        # Do not substitute a hand stopping or a second prop for the missing contact.
        if len(events) != 1:
            return None
        return events[0]
    return _activity(levels, fps)
