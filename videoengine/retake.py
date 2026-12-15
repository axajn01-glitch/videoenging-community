"""Condition a timing-only retake on the approved take's motion and framing."""

import hashlib
import json
import math
import re
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from scipy import ndimage
from scipy.interpolate import PchipInterpolator
from scipy.spatial import ConvexHull

from .prop_match import COLOR_NAMES, HUES, _colors, _object, _shape


def cup_travel(path, start, end, fps, description):
    """Observe a lift and return of the same colored prop in a selected source interval."""
    text = description.casefold()
    color = next((v for k, v in COLOR_NAMES.items() if k in text), None)
    color = color or next((v for v in HUES if v in text), None)
    if not color:
        return None
    bottoms, heights, last = [], [], None
    with av.open(str(path)) as clip:
        for i, frame in enumerate(clip.decode(video=0)):
            if i >= end:
                break
            if i < start:
                continue
            width = 160
            rgb = frame.reformat(
                width=width, height=round(frame.height * width / frame.width), format="rgb24"
            ).to_ndarray()
            strong, _ = _colors(rgb, color)
            found = _object(strong, last)
            if found is None:
                bottoms.append(np.nan)
                continue
            mask, (x, y, r, b) = found
            bottoms.append(float(np.quantile(np.where(mask)[0], 0.97)))
            heights.append(b - y)
            last = ((x + r) / 2, (y + b) / 2, max(b - y, r - x))
    values = np.asarray(bottoms)
    good = np.flatnonzero(np.isfinite(values))
    if len(values) < 8 or len(good) < 0.90 * len(values):
        return None
    curve = ndimage.median_filter(
        np.interp(np.arange(len(values)), good, values[good]), size=3, mode="nearest"
    )
    window = max(2, round(0.18 * fps))
    baseline = float(np.median(curve[:window]))
    final = float(np.median(curve[-window:]))
    peak = int(np.argmin(curve))
    excursion = min(baseline, final) - curve[peak]
    if not window <= peak < len(curve) - window or excursion < max(2.5, 0.12 * np.median(heights)):
        return None
    tolerance = max(0.8, min(0.09 * excursion, 0.04 * np.median(heights)))
    contact = next(
        (
            i
            for i in range(peak + 1, len(curve) - window + 1)
            if i in good and min(curve[i : i + window]) >= final - tolerance
        ),
        None,
    )
    if contact is None:
        return None
    off = next((i for i in range(1, peak + 1) if baseline - curve[i] >= max(1.2, 0.13 * excursion)), peak)
    half_height = (curve[peak] + final) * 0.5
    descent = peak + int(np.argmin(np.abs(curve[peak : contact + 1] - half_height)))
    return {
        "peak_lift_frame": peak,
        "lift_off_frame": off,
        "descending_halfway_frame": descent,
        "set_down_frame": contact,
        "frame_offsets_relative_to_selected_range": True,
        "observed_frames": len(good),
        "total_frames": len(values),
        "color": color,
        "peak_clearance_px": round(float(excursion), 2),
        "measurement_width_px": 160,
        "resting_bottom_initial_px": round(baseline, 2),
        "resting_bottom_final_px": round(final, 2),
    }


def before_contact_pause(instruction):
    return bool(
        re.search(
            r"(?:碰|触|接触|握|抓).{0,12}(?:之前|以前|前).{0,8}(?:停|顿|犹豫)|"
            r"(?:停顿|停住|悬停|停一下).{0,12}(?:再|然后).{0,8}(?:碰|触|握|抓)|"
            r"(?:pause|hesitat\w*)\s+before\b",
            instruction,
            re.IGNORECASE,
        )
    )


def _approach_frame(frames, prop, fps, *, short_clip_anchor=False):
    """Estimate the last approach pose before an occlusion reaches the object's edge."""
    text = prop.casefold()
    color = next((val for word, val in COLOR_NAMES.items() if word in text), None)
    if color is None:
        color = next((hue for hue in HUES if hue in text), None)
    first = np.asarray(frames[0])
    target = _shape(first, color, reference=True) if color else None
    if target:
        _, (x, y, right, bottom), _, _ = target
        if short_clip_anchor:
            outline = _object(_colors(first, color)[1])
            if outline is not None:
                component, (l, t, r, b) = outline
                closed = ndimage.binary_closing(component, iterations=max(1, round(0.026 * (b - t))))
                labels, n = ndimage.label(ndimage.binary_fill_holes(closed) & ~closed)
                if n:
                    hole = labels == np.argmax(np.bincount(labels.ravel())[1:]) + 1
                    centre = float(np.where(hole)[1].mean())
                    off_axis = abs(centre - target[2][0]) > 0.2 * (r - l)
                    if off_axis and hole.sum() >= max(30, 0.025 * (r - l) * (b - t)):
                        clear = first[hole].astype(float)
                        streak = 0
                        for i in range(2, len(frames) // 2):
                            change = np.abs(np.asarray(frames[i])[hole] - clear).mean(1)
                            streak = streak + 1 if np.mean(change > 18) >= 0.12 else 0
                            if streak == 2:
                                pre = max(1, i - 1 - max(2, round(0.16 * fps)))
                                return (
                                    pre,
                                    "approach before sustained occlusion of the handle opening",
                                    color,
                                )
        pad = max(3, (right - x) // 12)
        sides = [slice(max(0, edge - pad), min(first.shape[1], edge + pad)) for edge in (x, right)]
        patches = [first[y:bottom, side].astype(np.int16) for side in sides]
        for i in range(2, len(frames) // 2):
            frame = np.asarray(frames[i])
            coverage = [
                np.mean(np.abs(frame[y:bottom, side] - patch).mean(axis=2) > 25)
                for side, patch in zip(sides, patches)
            ]
            if max(coverage) >= 0.62:
                return max(1, i - max(2, round(fps * 0.17))), "motion crossing original prop edge", color
        # A dark loop can disappear from the strict body matte. Inspect the
        # outer silhouette before falling back to a fraction of the shot.
        outline = _object(_colors(first, color)[1])
        if outline:
            x, y, right, bottom = outline[1]
            pad = max(3, round(0.08 * (bottom - y)))
            rims = [slice(max(0, edge - pad), min(first.shape[1], edge + pad)) for edge in (x, right)]
            streak = 0
            for i in range(2, len(frames) // 2):
                delta = np.abs(np.asarray(frames[i]).astype(float) - first).mean(2)
                changes = [float(np.mean(delta[y:bottom, rim] > 22)) for rim in rims]
                streak = streak + 1 if max(changes) > 0.18 and max(changes) > 2 * min(changes) + 0.08 else 0
                if streak == 2:
                    lead = 1 if short_clip_anchor else max(2, round(fps * 0.17))
                    return (
                        max(1, i - 1 - lead),
                        "sustained approach at outer prop silhouette",
                        color,
                    )
    return max(1, round((len(frames) - 1) * 0.19)), "estimated early reach phase", color


def _handle_waypoint(frames, pre, color, fps):
    """Place the guided fingertips above the visible loop when the donor reached the opposite side."""
    plate = np.asarray(frames[0])
    anchor = _shape(np.asarray(frames[pre]), color, reference=True) if color else None
    if anchor is None:
        return None
    matte, (x, y, r, b), foot, _ = anchor
    holes, count = ndimage.label(ndimage.binary_fill_holes(matte) & ~matte)
    if not count:
        return None
    hole = holes == np.argmax(np.bincount(holes.ravel())[1:]) + 1
    hy, hx = np.where(hole)
    w, h = r - x, b - y
    if len(hx) < w * h * 0.012 or abs(hx.mean() - foot[0]) < 0.22 * w:
        return None
    reflected = hx.mean() < foot[0]
    # Work left-to-right in guide coordinates, restoring the original orientation on output.
    if reflected:
        plate = plate[:, ::-1]
        x = plate.shape[1] - r
        hx = plate.shape[1] - 1 - hx
    handle_x, handle_top = float(hx.mean()), float(hy.min())
    contact = np.asarray(frames[min(len(frames) - 1, pre + max(2, round(0.23 * fps)))])
    if reflected:
        contact = contact[:, ::-1]
    difference = np.abs(contact.astype(float) - plate).mean(2)
    padding = max(3, round(0.075 * w))
    near_side, handle_side = [
        difference[y:b, max(0, edge - padding) : min(plate.shape[1], edge + padding)] for edge in (x, x + w)
    ]
    if np.mean(near_side > 25) <= np.mean(handle_side > 25):
        return None
    yy, xx = np.mgrid[: plate.shape[0], : plate.shape[1]]
    changed = {}
    for i in range(max(1, pre - round(0.5 * fps)), min(len(frames), pre + round(1.2 * fps))):
        image = np.asarray(frames[i])
        f = image[:, ::-1] if reflected else image
        red, green, blue = f.astype(float).transpose(2, 0, 1)
        diff = np.abs(f.astype(float) - plate).mean(2)
        search = (xx > x - 1.12 * w) & (xx < x + 0.06 * w) & (yy > y + 0.16 * h) & (yy < y + 0.72 * h)
        warm = (red - green > 11) & (green - blue > 7) & (red > 195) & (blue > 115) & (diff > 25)
        points = search & warm
        if points.sum() < max(25, 0.025 * w * h):
            continue
        tip = float(np.quantile(xx[points], 0.995))
        hand_y = float(np.median(yy[points & (xx > tip - 0.18 * w)]))
        wrist, elbow = tip - 0.60 * w, tip - 1.50 * w
        hand = warm & (xx > wrist) & (xx < tip + 3) & (yy > hand_y - 0.36 * h) & (yy < hand_y + 0.32 * h)
        pts = np.column_stack(np.where(ndimage.binary_closing(hand, iterations=3)))
        if len(pts) < 12 or min(np.ptp(pts, axis=0)) < 3:
            continue
        hull = ConvexHull(pts)
        hand_mask = Image.new("L", frames[i].size)
        ImageDraw.Draw(hand_mask).polygon([(int(px), int(py)) for py, px in pts[hull.vertices]], fill=255)
        sleeve = (
            (xx > elbow)
            & (xx <= wrist + 0.15 * w)
            & (yy > hand_y + 0.01 * h)
            & (yy < hand_y + 0.40 * h)
            & (green > 150)
            & (blue > 125)
            & (red > 180)
        )
        alpha = ndimage.gaussian_filter(
            ndimage.binary_dilation((np.asarray(hand_mask) > 0) | sleeve, iterations=3).astype(float), 1.5
        )
        weight = min(
            1.0, max(0.0, 1 + (i - pre) / (0.50 * fps)), max(0.0, 1 - (i - pre - 1) / (1.10 * fps))
        )
        dx = (handle_x + 0.03 * w - tip) * weight
        dy = (handle_top - 0.14 * h - hand_y - 0.24 * h) * weight
        # Carry the wrist and fingertips together; extend only the intervening forearm.
        sweep = np.clip((xx - elbow) / (wrist + dx - elbow), 0, 1)
        src = [
            np.clip(yy - dy * sweep, 0, plate.shape[0] - 1),
            np.clip(xx - dx * sweep, 0, plate.shape[1] - 1),
        ]
        moved = ndimage.map_coordinates(alpha, src, order=1)[..., None]
        arm = np.stack([ndimage.map_coordinates(f[..., j], src, order=1) for j in range(3)], -1)
        clean = f * (1 - alpha[..., None]) + plate * alpha[..., None]
        guided = np.uint8(np.rint(clean * (1 - moved) + arm * moved))
        changed[i] = Image.fromarray(guided[:, ::-1] if reflected else guided)
    if pre in changed:
        for i, guided in changed.items():
            frames[i] = guided
        return {
            "feature": "visible loop opening",
            "frame_indices_relative_to_cut_in": True,
            "source_hover_frame": pre,
            "handle_center_xy": [round(float(np.where(hole)[1].mean()), 2), round(float(hy.mean()), 2)],
            "guided_source_range": [min(changed), max(changed)],
        }


def _contact_matte(frames, pre, color, fps):
    """Feather the moving forearm and the stationary target into a live plate."""
    shape = _shape(np.asarray(frames[pre]), color, reference=True) if color else None
    if shape is None:
        return None
    _, (x, y, right, bottom), _, _ = shape
    w, h = right - x, bottom - y
    contact = np.asarray(frames[min(len(frames) - 1, pre + max(2, round(0.23 * fps)))])
    diff = np.abs(contact.astype(float) - np.asarray(frames[0])).mean(2)
    pad = max(3, round(0.08 * w))
    reach = max(pad, round(1.2 * w))
    side_motion = []
    for start, stop in ((x - reach, x + pad), (right - pad, right + reach)):
        region = diff[y:bottom, max(0, start) : min(diff.shape[1], stop)]
        side_motion.append(float(region.mean()) if region.size else 0.0)
    left, other = side_motion
    # If both sides are quiet or ambiguous, include the approach corridor on both sides.
    x0 = x - 1.85 * w if left >= other * 0.8 else x
    x1 = right + 1.85 * w if other >= left * 0.8 else right
    box = (x0 - pad, y - 0.59 * h, x1 + pad, bottom + 0.19 * h)
    mask = Image.new("L", frames[pre].size)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=0.28 * h, fill=255)
    return mask.filter(ImageFilter.GaussianBlur(max(2, 0.08 * h)))


def _at_time(frames, t):
    i = math.floor(t)
    return Image.blend(frames[i], frames[min(i + 1, len(frames) - 1)], float(t - i))


def prepare_guide(source, destination, shot, nframes, fps, mirror, *, short_clip_anchor=False):
    """Make a timing guide only. The final video is a new Wan diffusion output."""
    with av.open(str(source)) as reader:
        stream = reader.streams.video[0]
        source_fps = float(stream.average_rate)
        lo, hi = shot.get("retake_range") or (0, None)
        prior = [
            f.to_image().convert("RGB")
            for i, f in enumerate(reader.decode(stream))
            if lo <= i and (hi is None or i < hi)
        ]
    if len(prior) < 8:
        raise ValueError("所选旧版的实际剪辑区间过短，无法定位接触前的动作。")
    pre, method, color = _approach_frame(
        prior, shot.get("references", {}).get("prop", ""), source_fps, short_clip_anchor=short_clip_anchor
    )
    original = list(prior)
    matte = None if short_clip_anchor else _contact_matte(original, pre, color, source_fps)
    waypoint = None
    target_handle = bool(
        re.search(r"柄|把手|提手|handle", shot.get("retake_instruction", ""), re.IGNORECASE)
    )
    if target_handle and not short_clip_anchor:
        waypoint = _handle_waypoint(prior, pre, color, source_fps)
    # Allocate a readable hesitation while keeping the action and its conclusion within the shot.
    count = nframes - 1
    pause_start = max(2, round(pre / (len(prior) - 1) * count * 0.85))
    if short_clip_anchor:
        # A tightly trimmed source may begin only a few frames before contact.
        # The new take still needs time to reach from its approved opening pose.
        pause_start = max(pause_start, round(min(0.7, count / fps * 0.15) * fps))
    pause_end = min(count - 3, pause_start + max(4, round(min(1.05, count / fps * 0.23) * fps)))
    # Follow the live approach throughout the pause. No stills are looped in the output.
    times = np.interp(
        np.arange(nframes), [0, pause_start, pause_end, count], [0, pre, pre + 0.85, len(prior) - 1]
    )
    # The head, gaze and background continue through the hesitation. Rejoin the
    # hand's timeline before the subsequent lift, so the plate cannot show a second prop.
    live_times = times.copy()
    recovery = min(count, pause_end + round(0.95 * fps))
    if matte is not None and recovery > pause_end + 1:
        live_end = min(pre + 0.85 * (pause_end - pause_start), times[recovery] - 1)
        knots = [pause_start, pause_end, recovery]
        source_times = [times[pause_start], live_end, times[recovery]]
        if source_times[0] < live_end:
            live_times[pause_start : recovery + 1] = PchipInterpolator(knots, source_times)(
                np.arange(pause_start, recovery + 1)
            )
    with av.open(str(destination), mode="w") as writer:
        stream = writer.add_stream("libx264", rate=fps)
        stream.width, stream.height = prior[0].size
        stream.pix_fmt = "yuv444p"
        stream.options = {"crf": "0", "preset": "fast"}
        for t, live_t in zip(times, live_times):
            image = prior[round(t)] if short_clip_anchor else _at_time(prior, t)
            if matte is not None and abs(t - live_t) > 0.001:
                image = Image.composite(image, _at_time(original, live_t), matte)
            if mirror:
                image = ImageOps.mirror(image)
            for packet in stream.encode(av.VideoFrame.from_image(image)):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)
    return {
        "source_in": lo,
        "source_out_exclusive": lo + len(prior),
        "precontact_estimate": lo + pre,
        "method": method,
        "guided_pause_frames": [pause_start, pause_end],
        "guide_frames": nframes,
        "whole_source_frame_indices": [lo + round(t) for t in times] if short_clip_anchor else None,
        "live_plate": {
            "localized": bool(np.max(live_times - times) > 0.001),
            "hand_source_range_during_pause": [
                round(float(times[k]) + lo, 2) for k in (pause_start, pause_end)
            ],
            "plate_source_range_during_pause": [
                round(float(live_times[k]) + lo, 2) for k in (pause_start, pause_end)
            ],
            "rejoined_at_output_frame": recovery,
            "matte_bbox": list(matte.getbbox()) if matte is not None else None,
        },
        "spatial_waypoint": waypoint,
        "spatial_conditioning": (
            "guided toward a resolved handle edge"
            if waypoint
            else "timing only: existing approach side or insufficient loop and bright foreground contrast"
            if target_handle
            else "timing only"
        ),
    }


class MotionGuideUnavailable(ValueError):
    """There is no observed trajectory suitable for a continuous retake."""


def _clear_reach(frames, estimate, color, fps):
    """Find the last moving hand pose with visible space beside a resolved handle."""
    width = min(160, frames[0].width)
    height = round(frames[0].height * width / frames[0].width)

    def rgb(i):
        return np.asarray(frames[i].resize((width, height), Image.Resampling.BOX))

    obj = _object(_colors(rgb(0), color)[1]) if color else None
    if not obj:
        return estimate, None
    mask, (left, top, right, bottom) = obj
    w, h = right - left, bottom - top
    closed = ndimage.binary_closing(mask)
    holes, count = ndimage.label(ndimage.binary_fill_holes(closed) & ~closed)
    if not count:
        return estimate, None
    y, x = np.where(holes == 1 + np.argmax(np.bincount(holes.ravel())[1:]))
    offset = x.mean() - (left + right) / 2
    if len(x) < 0.02 * w * h or abs(offset) < 0.18 * w:
        return estimate, None
    ys, xs = np.mgrid[:height, :width]
    handle_side = (xs - x.mean()) * np.sign(offset)
    rim = mask & (handle_side >= -0.10 * w)
    distance = ndimage.distance_transform_edt(~rim)
    roi = ((distance <= 0.6 * h) & (handle_side > -0.15 * w)
           & (ys > y.min() - 0.15 * h) & (ys < y.max() + 0.18 * h))
    # Occluding the hole can happen after the fingertips have touched the rim.
    # Walk back from that estimate along the actual approach. Use motion in a
    # small neighbourhood so this works with gloves and different skin tones.
    for i in range(min(estimate, len(frames) - 2), max(0, estimate - round(0.42 * fps)), -1):
        change = np.abs(rgb(i + 1).astype(float) - rgb(i - 1)).mean(axis=2)
        moving = ndimage.binary_opening((change > 10) & roi)
        if moving.sum() < max(5, round(0.008 * w * h)):
            continue
        gap = float(distance[moving].min())
        if max(2, 0.045 * h) <= gap <= 0.32 * h:
            return i, {"measurement_width": width, "rim_to_motion_px": round(gap, 2)}
    return estimate, None


def _approached_handle(frames, estimate, color, fps, lift):
    """Require the held pose to be an actual reach, not fingers resting near a handle."""
    pre, measured = _clear_reach(frames, estimate, color, fps)
    if not color:
        return pre, measured, None
    full = np.asarray(frames[0])
    obj = _object(_colors(full, color)[1])
    if obj is None:
        return pre, measured, None
    shape, (left, top, right, bottom) = obj
    w, h = right-left, bottom-top
    filled = ndimage.binary_closing(shape,iterations=max(1,round(.014*h)))
    holes,n = ndimage.label(ndimage.binary_fill_holes(filled) & ~filled)
    if not n:
        return pre, measured, None
    hole = holes == 1+np.argmax(np.bincount(holes.ravel())[1:])
    yy,xx = np.where(hole)
    sign = int(np.sign(xx.mean()-(left+right)/2))
    if len(xx)<.018*w*h or abs(xx.mean()-(left+right)/2)<.18*w:
        return pre, measured, None
    rim = right if sign==1 else left
    a,b = sorted((rim-sign*.18*w,rim+sign*1.15*w))
    box = (max(0,int(a)),max(0,int(top-.12*h)),min(full.shape[1],int(b)),min(full.shape[0],int(bottom+.37*h)))
    start = np.asarray(frames[0].crop(box),dtype=float)
    hole0 = full[yy,xx].astype(float)
    scores, covered = [], []
    for im in frames[:lift+1]:
        scores.append(float(np.abs(np.asarray(im.crop(box),dtype=float)-start).mean()))
        covered.append(float((np.abs(np.asarray(im)[yy,xx].astype(float)-hole0).mean(1)>18).mean()))
    contact = next((i for i in range(1,len(covered)-1) if min(covered[i:i+2])>=.18),None)
    if contact is None or contact<2:
        return pre, measured, None
    grasp_difference = float(np.median(scores[contact:min(lift+1,contact+max(2,round(.25*fps)))]))
    threshold = max(5., .26*grasp_difference)
    # Find an actual moving hand before intrusion into the handle opening. The
    # distance is to the nearest coherent patch of approach motion, measured
    # in the original raster. It is an image-space estimate, not centimetres.
    rows,cols=np.mgrid[box[1]:box[3],box[0]:box[2]]
    part=shape[box[1]:box[3],box[0]:box[2]]
    outer=part & ((cols-xx.mean())*sign > -.14*w)
    if not outer.any():
        raise MotionGuideUnavailable("原片杯柄边界无法核对。")
    distance=ndimage.distance_transform_edt(~outer)
    roi=((cols-xx.mean())*sign>-.12*w)&(rows>yy.min()-.27*h)&(rows<yy.max()+.37*h)
    middle=[]
    for i in range(1, contact):
        if scores[i]<threshold or covered[i]>.06:
            continue
        observed=np.asarray(frames[i].crop(box),dtype=float)
        delta=np.abs(observed-start).mean(axis=2)
        # A small connected movement beside the rim is enough even if the
        # hand only raised for one native frame between rest and contact.
        moving=ndimage.binary_opening((delta>15)&roi&~part)
        labels,nc=ndimage.label(moving)
        if not nc:
            continue
        motion=labels==(1+np.argmax(np.bincount(labels.ravel())[1:]))
        if motion.sum()<max(5,.012*w*h):
            continue
        gap=float(np.quantile(distance[motion],.025))
        if not max(1.5,.024*h)<=gap<=.7*h:
            continue
        gain=scores[i]/max(1,grasp_difference)
        score=min(1,gap/max(2,.10*h))*min(1,gain/.48)
        middle.append((score,i,gap,gain))
    if not middle:
        raise MotionGuideUnavailable("原片中没有同时可见手已伸出和杯柄前间隙的姿态。")
    nearly_clear=[item for item in middle if covered[item[1]]<=.025]
    _,pre,gap,gain=max(nearly_clear or middle)
    return pre, {
        "method":"unmodified observed reach before sustained handle occlusion",
        "reach_change_from_rest":round(scores[pre],2),
        "grasp_change_from_rest":round(grasp_difference,2),
        "fraction_of_grasp_change":round(gain,3),
        "aperture_change_fraction":round(covered[pre],3),
        "rim_to_motion_px":round(gap,2), "measurement_width":full.shape[1],
        "observed_handle_occlusion_offset":contact,
        "original_rgb_sha256":hashlib.sha256(np.asarray(frames[pre]).tobytes()).hexdigest(),
    }, None


def _timing_donor(source, cut):
    """Resolve a native take only when its original release receipt binds both streams."""
    lo,hi=cut
    with av.open(str(source)) as movie:
        rate=movie.streams.video[0].average_rate
        total=movie.streams.video[0].frames
    item=source.parent/"receipt.json"
    if not item.is_file():
        return source,lo,hi,float(rate),total,False,False
    origin=json.loads(item.read_text("utf-8"))
    meta=origin.get("video",{})
    if origin.get("video_backend")!="h3":
        return source,lo,hi,float(rate),total,False,False
    filename=meta.get("native_file")
    if (not filename or Path(filename).name!=filename or meta.get("transform") or
            meta.get("file")!=source.name or not meta.get("native_sha256") or not meta.get("sha256")):
        return source,lo,hi,float(rate),total,True,False
    native=source.parent/filename
    if not native.is_file():
        return source,lo,hi,float(rate),total,True,False
    for path,expected in ((source,meta["sha256"]),(native,meta["native_sha256"])):
        with path.open("rb") as file:
            if hashlib.file_digest(file,"sha256").hexdigest()!=expected:
                raise ValueError("原生源片或时间线源片与首剪回执不一致。")
    with av.open(str(native)) as movie:
        stream=movie.streams.video[0]
        nrate=stream.average_rate
        if not nrate or not rate or nrate<=rate or abs(stream.frames/nrate-total/rate)>1/rate:
            return source,lo,hi,float(rate),total,True,False
        native_lo=math.floor(lo*nrate/rate+.5)
        native_hi=min(stream.frames,math.ceil(hi*nrate/rate))
        return native,native_lo,native_hi,float(nrate),stream.frames,True,True


def continuous_h3(source, destination, shot, opening, ending, count, visible, mirror):
    """Build a continuous control trajectory. Only the subsequently sampled H3 result is delivered."""
    donor,lo,cut_out,rate,total,extended,native = _timing_donor(Path(source),shot["retake_range"])
    # A source can finish setting the object down in its editorial handles.
    hi=min(total,cut_out+round(.9*rate)) if extended else cut_out
    with av.open(str(donor)) as reader:
        prior = [f.to_image().convert("RGB") for i, f in enumerate(reader.decode(video=0)) if lo <= i < hi]
    prop = shot.get("references", {}).get("prop", "")
    travel = cup_travel(donor, lo, hi, rate, prop)
    if not travel:
        raise MotionGuideUnavailable("在所选首剪中不能定位同一道具的连续提起及放回。")
    pre, method, color = _approach_frame(prior, prop, rate, short_clip_anchor=True)
    pre, clearance, _ = _approached_handle(prior,pre,color,rate,travel["lift_off_frame"])
    if (re.search(r"柄|把手|提手|handle",shot.get("retake_instruction",""),re.I) and
            not (clearance and clearance.get("original_rgb_sha256"))):
        raise MotionGuideUnavailable("无法确认源片中已伸手且与把手分离的真实画格。")
    peak, down, land = (
        travel[k] for k in ("peak_lift_frame", "descending_halfway_frame", "set_down_frame")
    )
    if not 1 <= pre < peak < land < len(prior):
        raise MotionGuideUnavailable("所选源片中的预接触、提离和落回没有形成先后顺序。")
    with Image.open(opening) as image:
        first = image.convert("RGB")
    last = None
    if ending is not None:
        with Image.open(ending) as image:
            last = image.convert("RGB")
    if mirror:
        first = ImageOps.mirror(first)
        if last is not None:
            last = ImageOps.mirror(last)
    w, h = prior[0].size
    if first.size != (w, h) or (last is not None and last.size != (w, h)):
        raise ValueError("H3重拍的开场、末态及原始镜头需要相同画幅。")
    located = _object(_colors(np.asarray(prior[0]), color)[1]) if color else None
    if located is None:
        raise MotionGuideUnavailable("不能定位需要停顿的道具。")
    _, (x, y, r, b) = located
    # Retiming the entire lower half keeps fingers, wrists and both sleeves on a
    # single source clock. The feather runs above the elbow; the face remains live.
    rows = np.arange(h)
    mid = max(0, y - 0.75 * (b - y))
    feather = max(3, 0.13 * (b - y))
    alpha = np.clip((rows - mid + feather) / (2 * feather), 0, 1)
    lower = Image.fromarray(np.tile(np.uint8(np.rint(255 * alpha))[:, None], (1, w)))
    crop = (max(0, x - (r - x)), max(0, y - (b - y) // 3), min(w, r + (r - x)), min(h, b + (b - y) // 2))

    def descriptor(image):
        return np.asarray(image.crop(crop).resize((60, 48)), dtype=float)

    landed = descriptor(prior[land])
    # Choose an actual grasp with the cup still on the table; the arriving and
    # departing hand paths can then join at the same physical configuration.
    grip_stop = min(peak, travel["lift_off_frame"])
    if grip_stop <= pre + 1:
        raise MotionGuideUnavailable("原片没有可区分的接触前与握稳姿态。")
    grip = min(range(pre + 1, grip_stop), key=lambda i: np.abs(descriptor(prior[i]) - landed).mean())
    clear = descriptor(last if last is not None else prior[0])
    rest_stop = max(1, pre - round(0.26 * rate))
    rest = min(
        range(max(0, rest_stop - round(0.54 * rate)), rest_stop),
        key=lambda i: np.abs(descriptor(prior[i]) - clear).mean(),
    )
    if last is None:
        # Reuse the approved take's own clear hand and table geometry after
        # landing. Keep the performance of the face at the end of the shot.
        last = Image.composite(prior[rest], prior[-1], lower)

    def prop_origin(image):
        candidate = _object(_colors(np.asarray(image), color)[0])
        if not candidate:
            return None
        yy, xx = np.where(candidate[0])
        return np.array([np.median(xx), np.quantile(yy, 0.96)])

    def displacement(a, b):
        p, q = prop_origin(a), prop_origin(b)
        if p is None or q is None:
            return np.zeros(2)
        delta = q - p
        return delta if np.max(np.abs(delta)) < 0.25 * max(r - x, bottom - y) else np.zeros(2)

    bottom = b
    entry_shift = displacement(prior[grip], prior[land])
    final_shift = displacement(prior[rest], last)
    hold_in, hold_out, grasp_at, peak_at, down_at, land_at, release_at = [
        round((visible - 1) * f) for f in (0.19, 0.37, 0.47, 0.60, 0.70, 0.79, 0.95)
    ]
    if not 0 < hold_in < hold_out < grasp_at < peak_at < down_at < land_at < release_at < visible:
        raise MotionGuideUnavailable("镜长不足以分配停顿、提起、下降及松手。")
    ticks = np.arange(count)
    knots = [0, hold_in, hold_out, grasp_at, peak_at, down_at, land_at, count - 1]
    positions = [0, pre, pre, grip, peak, max(peak, down), land, len(prior) - 1]
    hand = np.clip(PchipInterpolator(knots, positions)(ticks), 0, len(prior) - 1)
    face = hand.copy()
    live_end = min(grip - 0.1, pre + (hold_out - hold_in) * rate / 24 * 0.75)
    if live_end > pre:
        face[hold_in : grasp_at + 1] = PchipInterpolator(
            [hold_in, hold_out, grasp_at], [pre, live_end, grip]
        )(np.arange(hold_in, grasp_at + 1))

    def ease(v):
        v = float(np.clip(v, 0, 1))
        return v * v * (3 - 2 * v)

    blend_in = max(3, round(0.03 * visible))
    target_in = max(land_at + blend_in, release_at - round(0.045 * visible))
    target_end = min(count - 1, release_at + round(0.055 * visible))
    with av.open(str(destination), mode="w") as writer:
        # The sampler's local MP4 accepts lossless RGB. This preserves the RGB
        # bytes of the selected hand, rim, tabletop and cuff during the hold.
        stream = writer.add_stream("libx264rgb", rate=24)
        stream.width, stream.height = w, h
        stream.pix_fmt = "rgb24"
        stream.options = {"crf": "0", "preset": "fast"}
        for i in ticks:
            # Each pose of the fingers and wrist comes from one observed frame.
            # Blending adjacent poses can put two moving fingers at one location.
            posed = prior[round(hand[i])]
            live = _at_time(prior, face[i])
            if i >= land_at:
                returning = grip + (rest - grip) * ease((i - land_at) / (release_at - land_at))
                retracting = prior[round(returning)]
                amount = ease((i - land_at) / (release_at - land_at))
                dx, dy = (1 - amount) * entry_shift + amount * final_shift
                if abs(dx) + abs(dy) > 0.05:
                    rgb = ndimage.shift(
                        np.asarray(retracting), (dy, dx, 0), order=1, mode="nearest", prefilter=False
                    )
                    retracting = Image.fromarray(rgb)
                posed = Image.blend(posed, retracting, ease((i - land_at) / blend_in))
            # During the approach and entire hover, copy the observed full
            # frame. The wrist, adjacent sleeve, cup and table edge must all
            # keep the geometry of that single exposure.
            result = posed if i<=hold_out else Image.composite(posed, live, lower)
            if i < blend_in:
                result = Image.blend(first, result, ease(i / blend_in))
            if i >= target_in:
                result = Image.blend(result, last, ease((i - target_in) / (target_end - target_in)))
            if mirror:
                result = ImageOps.mirror(result)
            for packet in stream.encode(av.VideoFrame.from_image(result)):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)
    return {
        "mode": "continuous_h3_v2v",
        "frames": count,
        "fps": 24,
        "source_in": lo,
        "source_out_exclusive": hi,
        "approved_cut_out_exclusive": cut_out,
        "used_source_tail_frames": hi - cut_out,
        "source_fps": rate,
        "donor_file":donor.name,
        "donor_is_original_native_video":native,
        "donor_sha256":hashlib.sha256(donor.read_bytes()).hexdigest(),
        "approved_timeline_range":list(shot["retake_range"]),
        "method": method,
        "precontact_estimate": lo + pre,
        "precontact_clearance": clearance,
        "observed_prop_travel": travel,
        "guided_pause_frames": [hold_in, hold_out],
        "output_knots": knots,
        "source_knots": [lo + p for p in positions],
        "release_reference": {
            "use": "retime the source approach in reverse after the observed landing",
            "ending_source": "confirmed_adjacent_pose" if ending is not None else "source_clear_hand_and_final_face",
            "donor_grip_frame": lo + grip,
            "donor_rest_frame": lo + rest,
            "landing_at": land_at,
            "release_at": release_at,
            "end_blend_interval": [target_in, target_end],
            "cup_registration_xy": [entry_shift.tolist(), final_shift.tolist()],
        },
        "live_plate_split_y": round(mid, 2),
    }


def condition_workflow(graph, uploaded, frames):
    # Build a fresh video-to-video diffusion job. Only the original opening latent is fixed.
    graph["70"] = {"class_type": "LoadVideo", "inputs": {"file": uploaded}}
    graph["71"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["70", 0]}}
    graph["72"] = {
        "class_type": "VAEEncodeTiled",
        "inputs": {
            "pixels": ["71", 0],
            "vae": ["39", 0],
            "tile_size": 512,
            "overlap": 64,
            "temporal_size": 48,
            "temporal_overlap": 8,
        },
    }
    graph["55"]["inputs"]["length"] = 1
    graph["73"] = {
        "class_type": "ReplaceVideoLatentFrames",
        "inputs": {"destination": ["72", 0], "source": ["55", 0], "index": 0},
    }
    for node, color, size in (("74", 0, 1), ("75", 16777215, (frames - 1) // 4)):
        graph[node] = {
            "class_type": "EmptyImage",
            "inputs": {"color": color, "width": 16, "height": 16, "batch_size": size},
        }
    graph["76"] = {"class_type": "ImageBatch", "inputs": {"image1": ["74", 0], "image2": ["75", 0]}}
    graph["77"] = {"class_type": "ImageToMask", "inputs": {"image": ["76", 0], "channel": "red"}}
    graph["78"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["73", 0], "mask": ["77", 0]}}
    graph["3"]["inputs"].update(latent_image=["78", 0], denoise=0.42)
