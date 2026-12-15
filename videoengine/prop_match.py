"""Match a stationary, saturated prop to its approved on-screen appearance."""

from pathlib import Path

import av
import numpy as np
from PIL import Image
from scipy import ndimage

HUES = {"red": 0, "orange": 24, "yellow": 50, "green": 120, "blue": 225, "purple": 285}
COLOR_NAMES = dict(zip("红橙黄绿蓝紫", HUES))


def _colors(rgb, color):
    hsv = np.asarray(Image.fromarray(rgb).convert("HSV"))
    h, s, v = hsv.transpose(2, 0, 1)
    distance = np.abs((h.astype(float) * (360 / 255) - HUES[color] + 180) % 360 - 180)
    return (distance < 12) & (s > 115) & (v > 54), (distance < 18) & (s > 75) & (v > 40)


def _object(mask, previous=None):
    labels, _ = ndimage.label(mask)
    sizes = np.bincount(labels.ravel())
    best = None
    score = 0
    height, width = mask.shape
    for i, box in enumerate(ndimage.find_objects(labels), 1):
        if box is None or sizes[i] < 30:
            continue
        y, x = box
        w, h = x.stop - x.start, y.stop - y.start
        if not 0.19 < w / h < 3.6 or max(w / width, h / height) > 0.48:
            continue
        weight = sizes[i] * min(1, sizes[i] / (w * h) * 2)
        if x.start == 0 or x.stop == width or y.start == 0 or y.stop == height:
            weight *= 0.08
        if previous:
            cx, cy, scale = previous
            d = ((x.start + x.stop) / 2 - cx) ** 2 + ((y.start + y.stop) / 2 - cy) ** 2
            if d > (1.3 * scale) ** 2:
                continue
            weight /= 1 + 8 * d / scale**2
        if weight > score:
            score, best = weight, (i, box)
    if best is None:
        return None
    i, (y, x) = best
    return labels == i, (x.start, y.start, x.stop, y.stop)


def _longest(values):
    padded = np.r_[False, values, False].astype(np.int8)
    left, right = np.where(np.diff(padded) == 1)[0], np.where(np.diff(padded) == -1)[0]
    if not len(left):
        raise ValueError("无法从所选颜色区分道具主体。")
    j = np.argmax(right - left)
    return int(left[j]), int(right[j])


def _shape(rgb, color, previous=None, *, reference=False):
    strong, soft = _colors(rgb, color)
    selected = _object(strong, previous)
    if selected is None:
        return None
    component, (x0, y0, x1, y1) = selected
    height = y1 - y0
    # A sustained vertical span locates the body independently of a handle, its
    # hole, coloured reflections below the object and thin details on the table.
    rows = component[y0 + int(0.2 * height) : y0 + int(0.64 * height) + 1, x0:x1]
    if rows.size == 0:
        return None
    columns = ndimage.binary_closing(np.pad(rows.mean(axis=0) > 0.65, 4), structure=np.ones(5))[4:-4]
    if not columns.any():
        return None
    xl, xr = _longest(columns)
    xl, xr = xl + x0, xr + x0
    core_start, core_end = xl + (xr - xl) // 4, max(xl + (xr - xl) // 4 + 1, xr - (xr - xl) // 4)
    yy = np.arange(max(0, y0 - 4), min(rgb.shape[0], y1 + 4))
    active = strong[yy, core_start:core_end].mean(axis=1) > 0.48
    if not active.any():
        return None
    top, bottom = _longest(active)
    top, bottom = int(yy[top]), int(yy[bottom - 1]) + 1
    # Pick the first sharp transverse edge near the base. A narrow horizontal
    # contact line often separates a reflective object from its coloured reflection.
    stripe = rgb[:, core_start:core_end, :].astype(float)
    energy = np.abs(np.diff(stripe, axis=0)).max(axis=2).mean(axis=1)
    search = np.arange(top + round(0.73 * (bottom - top)), min(len(energy) - 1, bottom + 1))
    dips = [
        int(k)
        for k in search
        if energy[k] >= 10 and energy[k] >= energy[k - 1] and energy[k] >= energy[k + 1]
    ]
    if reference and dips:
        bottom = min(rgb.shape[0], dips[0] + 4)
    top = max(0, top - max(2, round((bottom - top) * (0.065 if not reference else 0.045))))
    if bottom - top < 7:
        return None
    padding = max(4, round((bottom - top) * 0.1))
    xstart, xend = max(0, x0 - padding), min(rgb.shape[1], x1 + padding)
    clipped = soft[top:bottom, xstart:xend].copy()
    # Keep just the coloured component connected to the body.
    clustered, _ = ndimage.label(ndimage.binary_closing(np.pad(clipped, 2), iterations=2)[2:-2, 2:-2])
    center = clustered[
        clipped.shape[0] // 2,
        max(0, (xl + xr) // 2 - xstart - 2) : min(xend - xstart, (xl + xr) // 2 - xstart + 3),
    ]
    nonzero = center[center > 0]
    if not len(nonzero):
        return None
    shape = clustered == np.bincount(nonzero).argmax()
    # Interior dark stripes and a pale rim belong to the object. Large open
    # handle holes remain transparent, preserving their changing background.
    holes = ndimage.binary_fill_holes(shape) & ~shape
    hl, count = ndimage.label(holes)
    retained = np.zeros_like(shape)
    for index in range(1, count + 1):
        area = hl == index
        if area.sum() >= max(8, shape.sum() * 0.009):
            retained |= area
        else:
            shape |= area
    core = np.zeros_like(shape)
    core[:, max(0, xl - xstart - 2) : min(shape.shape[1], xr - xstart + 2)] = True
    if retained.any():
        handle = ndimage.binary_dilation(retained, iterations=max(3, int((bottom - top) * 0.11)))
        shape &= core | handle
    else:
        # Exclude thin horizontal shadows that are attached to the body.
        shape &= ndimage.binary_dilation(core, iterations=max(2, int((bottom - top) * 0.15)))
    # Follow the sides at the first fully visible body row up to the low-saturation rim.
    first = min(shape.shape[0] - 1, max(1, round((bottom - top) * 0.06)))
    rim_x = np.flatnonzero(shape[first] & core[first])
    if len(rim_x):
        shape[:first, rim_x[0] : rim_x[-1] + 1] = True
    if not reference:
        # Include pale specular rims and the highlights on both sides of the
        # original prop. They can extend several pixels beyond saturated red.
        body_width = xr - xl
        xlo = max(0, xl - xstart - round(body_width * 0.16))
        xhi = min(shape.shape[1], xr - xstart + round(body_width * 0.16))
        shape[: max(3, round((bottom - top) * 0.085)), xlo:xhi] = True
    _yy2, xx = np.nonzero(shape)
    if not len(xx):
        return None
    box = (int(xstart + xx.min()), top, int(xstart + xx.max() + 1), bottom)
    matte = np.zeros(strong.shape, bool)
    matte[top:bottom, xstart:xend] = shape
    return matte, box, ((xl + xr) / 2, bottom), strong


def _reference(path):
    try:
        with Image.open(path) as image:
            return np.array(image.convert("RGB"))
    except (OSError, ValueError):
        with av.open(str(path)) as clip:
            return next(clip.decode(video=0)).to_ndarray(format="rgb24")


def match_static_prop(source, reference_frame, destination, *, color="red"):
    """Render a full-length silent intermediate while leaving the source file intact."""
    color = COLOR_NAMES.get(color.removesuffix("色"), color.lower())
    if color not in HUES:
        raise ValueError("道具颜色应为红、橙、黄、绿、蓝或紫。")
    src, ref, dest = map(Path, (source, reference_frame, destination))
    rgb = _reference(ref)
    guide = _shape(rgb, color, reference=True)
    if guide is None:
        raise ValueError("参考画面中找不到可分离的指定颜色道具。")
    guide_mask, ref_box, ref_foot, ref_strong = guide
    l, t, r, b = ref_box
    alpha = ndimage.gaussian_filter(guide_mask.astype(float), 0.55)
    layer = Image.fromarray(np.dstack((rgb, np.uint8(255 * alpha)))[t:b, l:r], "RGBA")
    ref_level = np.median(rgb[guide_mask & ref_strong].max(axis=1))
    tracks, previous, original_silhouette = [], None, None
    last_height = None
    matched = 0
    partial = dest.with_suffix(".partial.mp4")
    try:
        with av.open(str(src)) as reader, av.open(str(partial), "w") as writer:
            input_stream = reader.streams.video[0]
            stream = writer.add_stream(
                "libx264rgb", rate=input_stream.average_rate, options={"crf": "0", "preset": "ultrafast"}
            )
            stream.width, stream.height, stream.pix_fmt = input_stream.width, input_stream.height, "rgb24"
            for i, frame in enumerate(reader.decode(input_stream)):
                image = frame.to_ndarray(format="rgb24")
                shape = _shape(image, color, previous)
                if shape is not None and last_height:
                    current_height = shape[1][3] - shape[1][1]
                    if not 0.72 * last_height <= current_height <= 1.38 * last_height:
                        # An abruptly shortened silhouette is no longer a reliable
                        # scale measurement. Keep the actual intervening foreground.
                        shape = None
                if shape is None and previous is None:
                    raise ValueError("目标镜头中找不到可跟踪的指定颜色道具。")
                if shape is None:
                    tracks.append({"frame": i, "box": None, "occluded": True})
                else:
                    mask, box, foot, strong = shape
                    x, y, x1, y1 = box
                    h = y1 - y
                    last_height = h
                    previous = ((x + x1) / 2, (y + y1) / 2, h)
                    # Rescale the approved silhouette, preserving aspect ratio,
                    # anchor on the original footprint, and adapt only exposure.
                    scale = h / (b - t)
                    w = max(1, round((r - l) * scale))
                    left = round(foot[0] - (ref_foot[0] - l) * scale)
                    local = layer.resize((w, h), Image.Resampling.LANCZOS)
                    margin = max(8, round(0.22 * h))
                    lx, rx = max(0, min(x, left) - margin), min(image.shape[1], max(x1, left + w) + margin)
                    ty, by = max(0, y - margin), min(image.shape[0], y1 + margin)
                    region = image[ty:by, lx:rx].copy()
                    old = mask[ty:by, lx:rx]
                    remove = ndimage.binary_dilation(old, iterations=max(3, round(h * 0.055)))
                    # Only replace source pixels around the old outline. Nearest
                    # background extends into the few revealed pixels at its edge.
                    _, nearest = ndimage.distance_transform_edt(remove, return_indices=True)
                    clean = region.copy()
                    clean[remove] = region[tuple(nearest[:, remove])]
                    soft_background = ndimage.gaussian_filter(clean.astype(float), (2.1, 2.1, 0))
                    clean[remove] = np.rint(soft_background[remove]).astype(np.uint8)
                    target = np.zeros((*region.shape[:2], 4), np.uint8)
                    xs = max(lx, left)
                    xe = min(rx, left + w)
                    target[y - ty : y1 - ty, xs - lx : xe - lx] = np.asarray(local)[:, xs - left : xe - left]
                    alpha = target[..., 3:4].astype(float) / 255
                    exposure = float(
                        np.clip(np.median(image[mask & strong].max(axis=1)) / max(1, ref_level), 0.78, 1.17)
                    )
                    result = clean * (1 - alpha) + np.minimum(255, target[..., :3] * exposure) * alpha
                    # Preserve foreground that crosses the originally coloured
                    # footprint. A changing background visible through the handle
                    # stays in the untouched pixels and the alpha cutout.
                    aligned = Image.fromarray(old[y - ty : y1 - ty, x - lx : x1 - lx]).resize(
                        (48, 64), Image.Resampling.NEAREST
                    )
                    if original_silhouette is None:
                        original_silhouette = aligned
                    expected = np.array(original_silhouette.resize((x1 - x, h), Image.Resampling.NEAREST))
                    inner = ndimage.binary_erosion(expected, iterations=max(3, round(h * 0.1)))
                    missing = inner & ~old[y - ty : y1 - ty, x - lx : x1 - lx]
                    local_rgb = region[y - ty : y1 - ty, x - lx : x1 - lx].astype(float)
                    red, green, blue = local_rgb.transpose(2, 0, 1)
                    missing &= (red > 85) & (green > 0.36 * red) & (blue > 0.2 * red)
                    if missing.sum() < max(15, inner.sum() * 0.055):
                        missing[:] = False
                    protect = np.zeros_like(old)
                    protect[y - ty : y1 - ty, x - lx : x1 - lx] = missing
                    protect = ndimage.binary_dilation(protect, iterations=1)
                    result[protect] = region[protect]
                    image[ty:by, lx:rx] = np.rint(result).astype(np.uint8)
                    tracks.append(
                        {
                            "frame": i,
                            "box": list(box),
                            "target_box": [left, y, left + w, y1],
                            "protected_pixels": int(protect.sum()),
                        }
                    )
                    matched += 1
                for packet in stream.encode(av.VideoFrame.from_ndarray(image, format="rgb24")):
                    writer.mux(packet)
            for packet in stream.encode():
                writer.mux(packet)
        if not tracks:
            raise ValueError("道具修正需要至少一帧源片。")
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)
    return {
        "method": "tracked_reference_matte",
        "color": color,
        "frames": len(tracks),
        "matched_frames": matched,
        "reference_box": list(ref_box),
        "first_box": tracks[0]["box"],
        "last_box": tracks[-1]["box"],
        "tracks": tracks,
    }
