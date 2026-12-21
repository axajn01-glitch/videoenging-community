"""Conservative cut matching on *displayed* source frames, with no synthetic pixels."""

import math
import re

import numpy as np
from PIL import Image

from . import edit_clock, storyboard_frames, visual_match
from .action_events import prop_boxes


def _valid(n):
    return type(n) is int and 0 <= n < 10**8


def _read(path, indices):
    """Keep ffmpeg reads small even when the editor skipped a source-frame gap."""
    frames = {}
    remaining = sorted(set(indices))
    while remaining:
        start = remaining[0]
        group = [i for i in remaining if i - start < 16]
        stop = group[-1] + 1
        decoded = visual_match._frames(path, start, stop)
        if len(decoded) != stop - start:
            raise ValueError("衔接帧解码不完整。")
        for i in group:
            frames[i] = decoded[i - start]
        remaining = remaining[len(group):]
    return frames


def _coarse(image):
    # This proxy is for comparisons only. The original aspect ratio is
    # checked before sampling and the actual video never passes through it.
    return np.asarray(image.resize((96, 96), Image.Resampling.BOX), dtype=np.float32)


def _background(a, b):
    """Check registration on distributed outer patches, excluding black bars.

    A similar histogram or a large area of matching plain wall does not
    establish the same camera. Require local structure in multiple quadrants.
    """
    y, x = np.indices((8, 8))
    outer = (x < 2) | (x >= 6) | (y < 2) | (y >= 6)

    def tiles(rgb):
        mono = rgb.mean(2).reshape(8, 12, 8, 12).transpose(0, 2, 1, 3).reshape(8, 8, -1)
        mean = mono.mean(-1, keepdims=True)
        return mono - mean, (mono > 20).mean(-1) > .75

    left, light_a = tiles(a)
    right, light_b = tiles(b)
    valid = outer & light_a & light_b & (np.minimum(left.std(-1), right.std(-1)) > 5)
    norm = np.linalg.norm(left, axis=2) * np.linalg.norm(right, axis=2)
    local = (left*right).sum(-1) / np.maximum(norm, 1.)
    same = valid & (local > .78)
    covered = int(np.unique((x[same]//4) + 2*(y[same]//4)).size)
    matches, count = int(same.sum()), int(valid.sum())
    return dict(patches=count, matched=matches, quadrants=covered,
                registered=covered >= 3 and matches >= max(6, .7*count))


def _compare(a, b):
    """Only compare a coherent background with enough texture, excluding common mattes."""
    visible = np.maximum(a.max(2), b.max(2)) >= 30
    if visible.mean() < .12:
        return None
    x, y = a[visible], b[visible]
    if min(x.mean(1).std(), y.mean(1).std()) < 6:
        return None
    delta = x - y
    brightness = np.median(delta, axis=0)
    residual = np.abs(delta - np.clip(brightness, -10, 10)).mean(1)
    background = (residual <= 17).mean()
    registration = _background(a, b)
    if background < .65 or max(abs(brightness)) > 28 or not registration["registered"]:
        return None
    # A jump of a small hand or prop may occupy less than one percent of a
    # static composition. Give the largest local differences some weight.
    tail = max(1, len(residual) // 40)
    peak = np.partition(residual, -tail)[-tail:].mean()
    score = residual.mean() + .12 * peak + .2 * abs(brightness).mean()
    return dict(score=round(float(score), 4), stable_fraction=round(float(background), 4),
                local_error=round(float(peak), 2), background=registration)


def _scores(samples, adjacent):
    if adjacent is None or len(samples) < 2:
        return {}
    path, anchor = adjacent
    reference = _read(path, [anchor])[anchor]
    if any(image.size != reference.size for image in samples.values()):
        return {}
    a = _coarse(reference)
    result = {}
    for n, image in samples.items():
        m = _compare(a, _coarse(image))
        if m is not None:
            result[n] = m["score"]
    return result


def align_window(path, first, last, *, previous=None, following=None,
                 head_slack=0, tail_slack=0, prop="", length=None, fixed=False, preferred=None):
    """Select inclusive source bounds inside the editor's legal head and tail handles.

    Each neighbour is (source_path, displayed_boundary_frame). The caller has
    already protected actions and opening/end locks. With fixed=True only
    whole-window translations preserving length are permitted.
    """
    if not (_valid(first) and _valid(last) and first <= last and
            _valid(head_slack) and _valid(tail_slack) and
            all(t is None or isinstance(t, (tuple, list)) and len(t) == 2 and _valid(t[1])
                for t in (previous, following))):
        raise ValueError("接点不在有效源片区间。")
    if length is None:
        length = last - first + 1 if fixed else 1
    if not _valid(length) or not 1 <= length <= last - first + 1:
        raise ValueError("源片不足以容纳完整动作。")
    top, bottom = min(first + head_slack, last - length + 1), max(last - tail_slack, first + length - 1)
    if fixed:
        low, high = max(first, bottom - length + 1), min(top, last - length + 1)
        start = preferred if preferred is not None else low
        if not (_valid(start) and low <= start <= high):
            raise ValueError("原选段超出允许的接点余量。")
        original = start, start + length - 1
        # Neighbour-aware adjustment must remain near the proposed edit.
        window = range(max(low, start - 12), min(high, start + 12) + 1)
        pairs = [(n, n + length - 1) for n in window]
    else:
        original = first, last
        pairs = [(i, j)
                 for i in range(first, min(top, first + 12) + 1) if previous is not None or i == first
                 for j in range(max(last - 12, bottom), last + 1) if following is not None or j == last
                 if j - i + 1 >= length]
    report = dict(before=list(original), after=list(original), candidates=len(pairs), status="retained")
    if len(pairs) < 2 or not (previous or following):
        return original[0], original[1], report
    start, end = original
    incoming = {i for i, _ in pairs} if previous else set()
    outgoing = {j for _, j in pairs} if following else set()
    try:
        samples = _read(path, incoming | outgoing)
        left = _scores({i: samples[i] for i in incoming}, previous)
        right = _scores({j: samples[j] for j in outgoing}, following)
    except (OSError, ValueError):
        report.update(status="insufficient", reason="无法核实两侧帧，保留原选段。")
        return original[0], original[1], report
    if start not in left:
        left = {}
    if end not in right:
        right = {}
    if not (left or right) or (fixed and ((previous and not left) or (following and not right))):
        report.update(status="insufficient", reason="切点无可比画面，保留原选段。")
        return original[0], original[1], report

    def safe(i, j):
        # When a side is measurable it must not get worse to hide a jump
        # at the opposite end. Never look through a cut or blackout.
        if (not left and not fixed and i != start) or (not right and not fixed and j != end):
            return False
        for scores, new, old in [(left, i, start), (right, j, end)]:
            if scores and (not all(k in scores for k in range(min(old, new), max(old, new) + 1))
                           or scores[new] > scores[old] + .05):
                return False
        return True

    def cost(pair):
        i, j = pair
        return left.get(i, 0.) + right.get(j, 0.), abs(i - start) + abs(j - end)

    best = min((pair for pair in pairs if safe(*pair)), key=cost)
    before, after = cost(original)[0], cost(best)[0]
    if before - after > max(.08, .02*before):
        report.update(status="aligned", after=list(best), reason="在动作保护范围内选择相邻画面差异更小的真实帧。")
    else:
        best = original
    report["scores"] = {
        side: dict(before=scores[old], after=scores[new]) for side, scores, old, new in
        (("in", left, start, best[0]), ("out", right, end, best[1])) if scores}
    return best[0], best[1], report


def _visible(track, tail):
    lo, hi = track.get("in_frame"), track.get("out_frame_exclusive")
    if not _valid(lo) or not _valid(hi) or hi <= lo:
        raise ValueError("接点缺少有效的源片范围。")
    order = edit_clock.selected(track)
    return list(order[-4:][::-1] if tail else order[:4])


def _bodies(frame, prop):
    """Approximate a mug body, discounting a thin handle and vertical highlights."""
    rgb = np.asarray(frame)
    w, h = frame.size
    ranked = []
    for x, y, r, b in prop_boxes(rgb, prop):
        width, height = r - x, b - y
        if not (.52 < width/height < 2 and min(width, height) >= 7
                and max(width/w, height/h) < .25):
            continue
        # Estimate the solid central column span when a handle extends just
        # beyond it. Use the centre swatch in this frame, never a fixed colour.
        crop = rgb[y:b, x:r].astype(np.float32)
        sample = crop[height//4:3*height//4, width//3:2*width//3]
        swatch = np.median(sample, axis=(0, 1))
        fill = (np.abs(crop - swatch).mean(2) < 55).mean(0)
        pixels = np.flatnonzero(fill >= .62)
        if len(pixels) < width*.48:
            continue
        if len(pixels) == pixels[-1] - pixels[0] + 1:
            x, r = x + int(pixels[0]), x + int(pixels[-1]) + 1
        if not .5 <= (r - x)/height <= 1.75:
            continue
        ranked.append(((r - x)*height, (x, y, r, b)))
    return sorted(ranked, reverse=True)


def _stable_region(edges, prop):
    """Require a unique dominant colour region over adjacent visible frames."""
    boxes = []
    for frame in edges:
        choices = _bodies(frame, prop)
        if not choices or (not boxes and len(choices) > 1 and choices[1][0] > .7*choices[0][0]):
            break
        x, y, r, b = choices[0][1]
        if boxes:
            x0, y0, r0, b0 = boxes[-1]
            if math.hypot((x + r - x0 - r0)/2, b - b0) > .28*max(r - x, b - y):
                break
        boxes.append((x, y, r, b))
    if len(boxes) < min(3, len(edges)) or len(boxes) < 2:
        return None
    x, y, r, b = boxes[0]
    return (x + r)/2, (y + b)/2, r - x, b - y


def match_transition(left, right, outgoing, incoming, output=None, *, prop="", left_shot=None,
                     right_shot=None, allow_correction=False):
    """Measure the final cut without replacing real poses or moving a held object.

    Applied corrections belong to align_window during selection. A remaining
    jump is reported, never painted over or baked into a retained take.
    """
    a, b = _visible(outgoing, True), _visible(incoming, False)
    row = dict(left_frame=a[0], right_frame=b[0], prop_detected=False)

    def report(status, reason):
        return dict(row, status=status, reason=reason)

    p, q = left_shot or {}, right_shot or {}
    row["same_framing"] = None
    row["position_comparable"] = False
    if p and q:
        from .cut_continuity import _DISCONTINUITY
        independent = any(_DISCONTINUITY.search(str(q.get(k) or ""))
                          for k in ("camera", "framing", "confirmed_shot", "retake_instruction"))
        scene_known = (p.get("segment_index") is not None and q.get("segment_index") is not None
                       or p.get("setting") and q.get("setting"))
        if independent or (scene_known and not storyboard_frames.same_scene(p, q)):
            return report("independent", "分段、场景或视角不同，保留原剪法。")
        sizes = [storyboard_frames.framing(s) for s in (p, q)]
        if all(sizes):
            row["same_framing"] = sizes[0] == sizes[1]
    if outgoing.get("prop_match") or incoming.get("prop_match"):
        return report("insufficient", "道具处理后的接点请按成片复核。")
    try:
        left_images, right_images = _read(left, a), _read(right, b)
    except (ValueError, OSError):
        return report("insufficient", "接点画面无法读取，保留现有剪法。")

    def side(images, seq, track):
        return [images[k].transpose(Image.Transpose.FLIP_LEFT_RIGHT) if track.get("horizontal_flip")
                else images[k] for k in seq]

    lframes, rframes = side(left_images, a, outgoing), side(right_images, b, incoming)
    if lframes[0].size != rframes[0].size:
        return report("insufficient", "两侧画幅不一致，不能核对位置。")
    metrics = _compare(_coarse(lframes[0]), _coarse(rframes[0]))
    if not metrics:
        return report("insufficient", "背景、光照或纹理不足以核实位置。")
    row["metrics"] = metrics
    change = np.asarray(lframes[0], dtype=np.float32) - np.asarray(rframes[0])
    metrics["rgb_mae"] = round(float(np.abs(change).mean()), 3)
    metrics["samples"] = [len(a), len(b)]
    # A screen-space displacement cannot establish a prop jump during a
    # reframing or ongoing camera movement. Keep the measurements distinct.
    moving = any(visual_match._motion(images) for images in (lframes[:3][::-1], rframes[:3]))
    row["position_comparable"] = row["same_framing"] is not False and not moving
    metrics["moving_texture"] = moving
    prop = str(prop or "")
    cup = re.search(r"杯|\\b(?:cup|mug)\\b", prop, re.I)
    if cup:
        u, v = _stable_region(lframes, prop), _stable_region(rframes, prop)
        if u and v and .60 < u[2]/v[2] < 1.7 and .70 < u[3]/v[3] < 1.43:
            w, h = outgoing.get("size") or lframes[0].size
            rx, ry = w/lframes[0].width, h/lframes[0].height

            def center(box):
                return [round(rx*box[0], 1), round(ry*box[1], 1)]

            dx, dy = (v[0] - u[0])*rx, (v[1] - u[1])*ry
            amount = math.hypot(dx, dy)
            row.update(prop_detected=True, prop_shift_px=round(amount, 1),
                       prop=dict(left_center=center(u), right_center=center(v),
                                 dx_px=round(dx, 1), dy_px=round(dy, 1), basis="consistent_colour_regions"))
            if row["position_comparable"] and amount > max(3, .5*min(u[2]*rx, v[2]*rx)):
                return report("review", f"杯身同色区域中心相差约 {amount:.0f} 像素，请核对手与杯的位置。")
    if row["same_framing"] is False:
        # A linked opening can visually match even when its shot description
        # asks for a different angle. Report only the observed screen match.
        if (incoming.get("source_opening_locked") and b[0] == 0 and not moving
                and metrics["stable_fraction"] >= .95 and metrics["local_error"] < 30
                and metrics["rgb_mae"] < 8 and (not cup or row.get("prop_shift_px", math.inf) <= 3)):
            row["linked_opening_match"] = True
            estimate = f"杯身中心相差约 {row['prop_shift_px']:.0f} 像素。" if row["prop_detected"] else ""
            return report("matched", f"分镜标注的景别不同，实际接续首帧与前镜背景吻合。{estimate}")
        distance = f"杯身在画面中相差约 {row['prop_shift_px']:.0f} 像素，" if row["prop_detected"] else ""
        return report("independent", f"分镜标注的景别不同。{distance}不能据此判断实物移位。")
    if moving:
        return report("insufficient", "画面仍在移动，无法区分运镜与主体位置变化。")
    if metrics["stable_fraction"] < .83 or metrics["local_error"] > 85:
        return report("review", "切点有局部姿态或构图差异，请核对动作和手部位置。")
    if not row["prop_detected"] and cup:
        return report("insufficient", "杯身颜色或遮挡不明确，保留原画面。")
    return report("matched", "可比画面未见明显位置突变，人物和手别仍需看片。")
