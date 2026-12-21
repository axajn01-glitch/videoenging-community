"""Read-only cut inspection on verified local videos, in display-frame coordinates.

Measurements describe pixels, not identities, actions or story errors. Review
thresholds are editorial prompts, not probabilities. A tight reframe can change
the entire spatial signature of an otherwise continuous scene.
"""

import base64
import io
import math
from pathlib import Path
import re
import subprocess

import numpy as np
from PIL import Image


_WINDOW = 4
_PIXELS = 4096 * 2160


def _frames(path, start, stop):
    """Decode in display order, never time-seek or duplicate an unavailable frame."""
    source = Path(path)
    if not source.is_file():
        raise ValueError("视频缺失，请检查本版镜头素材。")
    filters = (f"trim=start_frame={start}:end_frame={stop},"
               "scale=w='min(iw,640)':h='min(ih,640)':force_original_aspect_ratio=decrease:"
               "flags=area,format=rgb24")
    try:
        raw = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
             "-protocol_whitelist", "file,pipe", "-format_whitelist",
             "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi",
             "-threads", "1", "-max_pixels", str(_PIXELS), "-i", str(source.resolve()),
             "-map", "0:v:0", "-vf", filters, "-fps_mode", "passthrough",
             "-frames:v", str(stop - start), "-c:v", "ppm", "-f", "image2pipe", "pipe:1"],
            check=True, timeout=35, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法读取这段视频，请检查视频和本机 FFmpeg。") from exc
    # P6 is FFmpeg's uncompressed RGB format. Reading its fixed header avoids
    # guessing the scaled width/height (or rounding a crop by one pixel).
    images = []
    cursor = 0
    header = re.compile(rb"P6\s+(\d+)\s+(\d+)\s+255\n")
    while cursor < len(raw):
        match = header.match(raw, cursor)
        if not match:
            raise ValueError("无法确认解码帧的边界。")
        size = tuple(map(int, match.groups()))
        end = match.end() + 3 * math.prod(size)
        if (min(size) < 8 or max(size) > 640 or end > len(raw)
                or (images and images[0].size != size) or len(images) >= stop - start):
            raise ValueError("视频帧不完整或画幅发生变化。")
        images.append(Image.frombytes("RGB", size, raw[match.end():end]))
        cursor = end
    return images


def _preview(image):
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def _validate_roi(roi):
    if (not isinstance(roi, (list, tuple)) or len(roi) != 4
            or not all(type(n) in (int, float) and 0 <= n <= 1 for n in roi)):
        raise ValueError("框选区域需要四个 0 到 1 之间的坐标。")
    x, y, w, h = roi
    if min(w, h) <= 0 or x + w > 1.000001 or y + h > 1.000001:
        raise ValueError("框选区域超出画面或没有宽高。")


def _box(image, roi):
    x, y, w, h = roi
    l, r = round(image.width * x), round(image.width * (x + w))
    t, b = round(image.height * y), round(image.height * (y + h))
    if min(r - l, b - t) < 6:
        raise ValueError("框选区域太小，请在两幅图中分别选取至少 6 × 6 像素。")
    return l, t, r, b


def _sample(image):
    return np.asarray(image.resize((96, 96), Image.Resampling.BILINEAR), dtype=float)


def _gray(rgb):
    return rgb @ np.array([.299, .587, .114])


def _edges(gray):
    # Coarse spatial bins tolerate small translations. Normalising edge mass
    # prevents an exposure shift from dominating the composition measurement.
    gy, gx = np.gradient(gray)
    energy = np.clip(np.hypot(gy, gx) - 3, 0, 50)
    if energy.mean() < .18:
        return None
    grid = energy.reshape(8, 12, 8, 12).sum(axis=(1, 3))
    return grid / grid.sum()


def _channels(rgb):
    y = _gray(rgb)
    cb = .564 * (rgb[:, :, 2] - y)
    cr = .713 * (rgb[:, :, 0] - y)
    return cb, cr


def _chroma(rgb):
    # Compare blue and red chroma using soft bins so a tiny hue change near a
    # bin boundary doesn't look like a complete palette change.
    x, y = (np.clip(channel + 128, 0, 255).ravel() / 32 for channel in _channels(rgb))
    i, j = x.astype(int), y.astype(int)
    dx, dy = x - i, y - j
    result = np.zeros((9, 9))
    for a, u in enumerate((1 - dx, dx)):
        for b, v in enumerate((1 - dy, dy)):
            np.add.at(result, (i + a, j + b), u * v)
    return result / result.sum()


def _distance(a, b):
    return round(float(np.abs(a - b).sum()) * 50, 1)


def _localized_change(a, b):
    """Locate a concentrated change missed by a global palette check.
    Same screen coordinates only; neither location nor colour is an identity."""
    u, v = _channels(a)
    p, q = _channels(b)
    mask = np.hypot(p - u, q - v) >= 42
    if not .003 <= mask.mean() <= .18:
        return None
    density = mask.reshape(12, 8, 12, 8).mean(axis=(1, 3))
    if density.max() < .5:
        return None
    # Averaging the densest tiles would point between two disconnected changes.
    # Select the peak with the strongest neighbourhood instead.
    padded = np.pad(density, 1)
    support = np.lib.stride_tricks.sliding_window_view(padded, (3, 3)).mean(axis=(2, 3))
    score = density + support
    i, j = np.unravel_index(score.argmax(), score.shape)
    return dict(x=round((int(j) + .5) / 12, 3), y=round((int(i) + .5) / 12, 3),
                changed_area_pct=round(float(mask.mean()) * 100, 1))


def _shift(before, after):
    """Phase correlation on an individual frame pair. Reject weak, repeated
    patterns and peaks that don't improve alignment in the actual overlap."""
    if min(before.std(), after.std()) < 3:
        return None
    h, w = before.shape
    window = np.outer(np.hanning(h), np.hanning(w))
    x, y = (a - a.mean() for a in (before, after))
    if np.abs(x - y).mean() < .5:
        return None
    cross = np.fft.fft2(y * window) * np.conj(np.fft.fft2(x * window))
    mag = np.abs(cross)
    corr = np.fft.ifft2(cross / np.maximum(mag, mag.max() * 1e-5 + 1e-9)).real
    iy, ix = np.unravel_index(corr.argmax(), corr.shape)
    peak = corr[iy, ix]
    corr[iy, ix] = 0
    dy, dx = int((iy + h // 2) % h - h // 2), int((ix + w // 2) % w - w // 2)
    if (not (dx or dy) or abs(dx) > w / 5 or abs(dy) > h / 5
            or peak < .09 or peak < corr.max() * 1.5):
        return None
    area = (slice(max(0, dy), min(h, h + dy)), slice(max(0, dx), min(w, w + dx)))
    aligned = np.roll(x, (dy, dx), axis=(0, 1))[area]
    error = np.mean(np.abs(aligned - y[area]))
    if error > .65 * np.mean(np.abs(x[area] - y[area])):
        return None
    return dx, dy


def _trace(grays, box, outgoing):
    """Follow a distinct patch near the user's mark. Search back from the
    outgoing frame or forward from the incoming frame. Never cross the cut."""
    if outgoing:
        grays = list(reversed(grays))
    height, width = grays[0].shape
    l, t, r, b = box
    if min(b - t, r - l) < 8:
        return []
    # Keep work independent of original source resolution and box area.
    x, y = (l + r) // 2, (t + b) // 2
    hw, hh = min(24, (r - l) // 2), min(24, (b - t) // 2)
    target = grays[0][y - hh:y + hh, x - hw:x + hw]
    if target.std() < 6:
        return []
    target = target - target.mean()
    target /= np.sqrt((target * target).sum())
    vectors = []
    for frame in grays[1:]:
        x0, y0 = max(0, x - hw - 9), max(0, y - hh - 9)
        field = frame[y0:y + hh + 9, x0:x + hw + 9]
        patches = np.lib.stride_tricks.sliding_window_view(field, target.shape)
        delta = patches - patches.mean(axis=(-2, -1), keepdims=True)
        denom = np.sqrt((delta * delta).sum(axis=(-2, -1)))
        scores = (delta * target).sum(axis=(-2, -1)) / np.maximum(denom, 1)
        iy, ix = np.unravel_index(scores.argmax(), scores.shape)
        best = scores[iy, ix]
        # Reject matches at the search limit or with another plausible location.
        scores[max(0, iy - 1):iy + 2, max(0, ix - 1):ix + 2] = -1
        nx, ny = x0 + hw + int(ix), y0 + hh + int(iy)
        dx, dy = nx - x, ny - y
        if (best < .8 or best - scores.max() < .06 or max(abs(dx), abs(dy)) == 9
                or nx + hw >= width or ny + hh >= height or nx <= hw or ny <= hh):
            break
        vectors.append(((-dx, -dy) if outgoing else (dx, dy)) if dx or dy else None)
        x, y = nx, ny
    return vectors


def _motion(frames, roi=None, outgoing=False):
    side = 168 if roi is None else 320
    size = tuple(round(v * min(1, side / max(frames[0].size))) for v in frames[0].size)
    if min(size) < 20 or len(frames) < 3:
        return None
    grays = [np.asarray(a.convert("L").resize(size, Image.Resampling.BILINEAR),
                        dtype=float) for a in frames]
    if roi is None:
        vectors = [_shift(a, b) for a, b in zip(grays, grays[1:])]
    else:
        x, y, w, h = roi
        box = (round(x * size[0]), round(y * size[1]), round((x + w) * size[0]), round((y + h) * size[1]))
        vectors = _trace(grays, box, outgoing)
    reliable = [v for v in vectors if v is not None]
    if len(reliable) < 2:
        return None
    # At least two consecutive observations must support one direction.
    pairs = [(a, b) for a, b in zip(vectors, vectors[1:]) if a and b]
    if not pairs or any(np.dot(a, b) < .7 * math.hypot(*a) * math.hypot(*b) for a, b in pairs):
        return None
    dx, dy = np.median(reliable, axis=0)
    direction = round(math.atan2(dy, dx) * 4 / math.pi) % 8
    return dict(direction=["右", "右下", "下", "左下", "左", "左上", "上", "右上"][direction],
                vector=[round(float(dx), 2), round(float(dy), 2)], grid=list(size))


def _motion_check(left, right, metrics, add, *, unreliable, regions=None):
    name = "选区位移" if regions else "运动方向"
    if min(len(left), len(right)) < 3:
        add(name, "至少需要每镜 3 帧，当前只比较切点画面。", "unknown")
        return
    if unreliable:
        add(name, "两侧光线或构图差别较大，无法直接对照方向。", "unknown")
        return
    first, second = regions or (None, None)
    a, b = _motion(left, first, outgoing=True), _motion(right, second)
    metrics["region_motion" if regions else "motion"] = [a, b]
    if not a or not b:
        add(name, "未测得两侧稳定的纹理位移，请播放后核对。", "unknown")
        return
    u, v = a["vector"], b["vector"]
    cosine = np.dot(u, v) / (math.hypot(*u) * math.hypot(*v))
    level = "review" if cosine < -.5 else "ok" if cosine >= .7 else "unknown"
    explanation = "仅跟随两个选框各自的中心纹理。" if regions else "运镜也会产生图像位移。"
    add(name, f"前镜向{a['direction']}，后镜向{b['direction']}。" + explanation, level)


def compare(left_path, right_path, *, left_frame, right_frame, left_roi=None, right_roi=None,
            left_start=0, right_stop=None):
    """Compare zero-based outgoing/incoming frames. Paths and trim bounds must
    come from the server's verified take records. right_stop is exclusive.

    Optional paired boxes are normalised [x, y, width, height] in each image.
    These describe the user's correspondence hypothesis, not a detected object.
    """
    if (any(type(n) is not int or not 0 <= n < 10**8 for n in (left_start, left_frame, right_frame))
            or left_start > left_frame or (right_stop is not None and
            (type(right_stop) is not int or not right_frame < right_stop <= 10**8))):
        raise ValueError("切点帧号或可见区间无效。")
    if (left_roi is None) != (right_roi is None):
        raise ValueError("请同时框选前后两幅图中的对应区域。")
    if left_roi is not None:
        _validate_roi(left_roi)
        _validate_roi(right_roi)
    start = max(left_start, left_frame + 1 - _WINDOW)
    stop = min(right_stop or right_frame + _WINDOW, right_frame + _WINDOW)
    if left_path == right_path and left_frame + 1 == right_frame:
        both = _frames(left_path, start, stop)
        left, right = both[:right_frame - start], both[right_frame - start:]
    else:
        left = _frames(left_path, start, left_frame + 1)
        right = _frames(right_path, right_frame, stop)
    if len(left) != left_frame - start + 1 or not right:
        raise ValueError("视频中没有指定的剪接帧，请检查取用区间。")
    before, after = left[-1], right[0]
    checks = []
    metrics = dict(frames=[left_frame, right_frame], sample_counts=[len(left), len(right)])

    def add(name, detail, level):
        checks.append(dict(name=name, detail=detail, level=level))

    a, b = _sample(before), _sample(after)
    gray_a, gray_b = _gray(a), _gray(b)
    light = [round(float(gray.mean()) * 100 / 255, 1) for gray in (gray_a, gray_b)]
    metrics["luma_pct"] = light
    dim = min(light) < 5
    add("画面亮度", f"前镜 {light[0]}%，后镜 {light[1]}%。" + ("暗场可能影响判断。" if dim else ""),
        "review" if abs(light[0] - light[1]) >= 15 else "unknown" if dim else "ok")

    edge_a, edge_b = _edges(gray_a), _edges(gray_b)
    layout = palette = None
    if dim:
        add("色彩分布", "有一侧过暗，颜色依据不足。", "unknown")
    else:
        palette = _distance(_chroma(a), _chroma(b))
        add("色彩分布", f"全画面色度分布差 {palette}%。", "review" if palette >= 35 else "ok")
    if dim or edge_a is None or edge_b is None:
        add("构图变化", "可比轮廓不足，请人工核对。", "unknown")
    else:
        layout = _distance(edge_a, edge_b)
        add("构图变化", f"各区域轮廓分布差 {layout}%。" + ("请核对是否有意切换景别或场景。" if layout >= 45 else ""),
            "review" if layout >= 45 else "ok")
    metrics.update(chroma_difference_pct=palette, edge_difference_pct=layout)
    # A change to a low-contrast colour can remove the subject's luma
    # outline. The surrounding stable pixels can still justify a local check.
    aligned = layout is not None and layout <= 30 or (np.abs(gray_a - gray_b) < 10).mean() > .80
    if left_roi is None and aligned and palette is not None and palette < 35:
        spot = _localized_change(a, b)
        if spot:
            metrics["local_change"] = spot
            add("局部色差", f"画面有 {spot['changed_area_pct']}% 的区域色度明显变化。"
                f"可从左侧 {spot['x']:.0%}、顶部 {spot['y']:.0%} 附近框选复核。", "review")
    _motion_check(left, right, metrics, add,
                  unreliable=dim or (layout or 0) >= 50 or (palette or 0) >= 60)
    if left_roi is not None:
        crop_a = before.crop(_box(before, left_roi))
        crop_b = after.crop(_box(after, right_roi))
        x, y = _sample(crop_a), _sample(crop_b)
        metrics["regions"] = [list(left_roi), list(right_roi)]
        if min(_gray(x).mean(), _gray(y).mean()) < 12:
            add("框选区域", "选区过暗，无法核对细节。", "unknown")
        else:
            color = _distance(_chroma(x), _chroma(y))
            light_delta = round(float((_gray(y).mean() - _gray(x).mean()) * 100 / 255), 1) or 0.
            metrics.update(region_chroma_difference_pct=color, region_luma_change=light_delta)
            add("选区光色", f"色度分布差 {color}%，亮度变化 {light_delta:+.1f} 个百分点。",
                "review" if color >= 35 or abs(light_delta) >= 15 else "ok")
            ex, ey = _edges(_gray(x)), _edges(_gray(y))
            if ex is None or ey is None:
                add("选区轮廓", "选区缺少可比纹理。", "unknown")
            else:
                difference = _distance(ex, ey)
                metrics["region_edge_difference_pct"] = difference
                add("选区轮廓", f"缩放至相同大小后的轮廓分布差 {difference}%。",
                    "review" if difference >= 45 else "ok")
            _motion_check(left, right, metrics, add, regions=[left_roi, right_roi],
                          unreliable=color >= 60 or abs(light_delta) >= 45)
    count = sum(row["level"] == "review" for row in checks)
    if count:
        summary = f"{count} 项变化值得回看，换景或运镜也可能造成差异。"
    elif not any(row["level"] == "ok" for row in checks):
        summary = "画面依据不足，请回看原片。"
    else:
        summary = "可测项目未见明显突变，仍需回看人物与动作。"
    return dict(summary=summary, checks=checks, metrics=metrics,
                left_image=_preview(before), right_image=_preview(after))
