"""Derive geometric hints for a local image edit while retaining its approved reference."""

import re

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from scipy import ndimage
from scipy.interpolate import PchipInterpolator

from .prop_match import COLOR_NAMES, _colors, _object, _shape


def _eyes(frame):
    from .editing import _eye_region
    gray = frame.convert("L")
    for w in (160, 256, 320, 120):
        h = max(1, round(w * gray.height / gray.width))
        if min(w, h) < 24:
            continue
        small = np.asarray(gray.resize((w, h), Image.Resampling.BOX))
        eyes = _eye_region(small)
        if eyes:
            return [round(eyes[n] * (frame.width / w if n % 2 == 0 else frame.height / h))
                    for n in range(4)]
    return None


def _push_in(reference, instruction, width, height):
    """Condition the image model with the requested crop of the approved frame."""
    with Image.open(reference) as original:
        frame = ImageOps.fit(original.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)
    close = bool(re.search(r"特写|近景|脸部|close[ -]?up|collarbones|shoulders", instruction, re.I))
    fraction = 0.44 if close else 0.61
    focus_x, focus_y = width * .50, height * .36
    face = None
    if re.search(r"脸|头部|头肩|眼|人物|少女|女孩|男子|女子|face|eyes|head|person|girl|woman|man\b", instruction, re.I):
        face = _eyes(frame)
        if face:
            focus_x, focus_y = (face[0] + face[2]) / 2, (face[1] + face[3]) / 2
            # Keep eyes and head inside the frame, leaving space below for hands in a medium shot.
            desired_width = .34 if close else .20
            fraction = min(.77, max(.32, (face[2] - face[0]) / (width * desired_width)))
    cw, ch = max(1, round(width * fraction)), max(1, round(height * fraction))
    x = min(width - cw, max(0, round(focus_x - cw * min(.65, max(.35, focus_x / width)))))
    y = min(height - ch, max(0, round(focus_y - ch * (.39 if close else .27))))
    box = (x, y, x + cw, y + ch)
    canvas = frame.crop(box).resize((width, height), Image.Resampling.LANCZOS)
    return canvas, Image.new("L", (width, height), 136), {
        "method": "diffusion_push_in", "source_size": list(frame.size), "crop_xyxy": list(box),
        "focus_eye_region": face, "relative_scale": round(width / cw, 4),
        "prompt_suffix": "Use the supplied tighter composition. Preserve the face, hairstyle, garment "
                         "construction, hand positions and room geometry visible in this crop, "
                         "except for the changes explicitly requested.",
    }


def layout(reference, instruction, width, height, source_description="", *, head_pose=None):
    """Derive a latent guide when an edit specifies a geometric change."""
    closer=re.search(r"推近|拉近|移近|切近|收紧构图|zoom in|push in|reframe (?:much )?closer|tight (?:cinematic )?close.up",
                     instruction,re.I)
    cropped = _push_in(reference,instruction,width,height) if closer else None
    if head_pose:
        from . import gaze_pose
        if cropped:
            frame, base_mask, crop_note = cropped
        else:
            with Image.open(reference) as src:
                frame=ImageOps.fit(src.convert("RGB"), (width,height),method=Image.Resampling.LANCZOS)
        guided=gaze_pose.layout(frame,head_pose)
        if guided:
            frame, mask, note = guided
            if cropped:
                note["reframe"] = crop_note
                mask=ImageChops.lighter(mask,base_mask.point(lambda v:round(v*.70)))
            gaze=("Her or his gaze is lowered toward the object in front, face centered." if head_pose["stage"]=="before_cue" else
                  f"The face is in three-quarter profile toward screen {head_pose['side']}. Eyes are open, "
                  f"both pupils looking horizontally to the {head_pose['side']} edge of the picture.")
            note.update(source_size=list(frame.size),prompt_suffix=gaze+" Preserve the subject's identity. "
                        "Resolve the changed facial contours naturally and keep the body still.")
            return frame,mask,note
    if cropped:
        return cropped
    if (re.search(r"只(?:调整|改变|改动).{0,12}(?:头部|视线|眼神)", instruction)
            and re.search(r"双手.{0,18}(?:保持|不动|原位)", instruction)):
        with Image.open(reference) as src:
            frame = ImageOps.fit(src.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)
        eyes = _eyes(frame)
        if eyes:
            l, t, r, b = eyes
            span = r - l
            box = (round(l - .65 * span), round(t - 1.05 * span),
                   round(r + .65 * span), round(b + 1.10 * span))
        else:
            box = (0, 0, width, round(.62 * height))
        mask = Image.new("L", frame.size, 0)
        ImageDraw.Draw(mask).ellipse(box, fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(2, round(.025 * width))))
        return frame, mask, {"method": "reaction_head_pose", "focus_eye_region": eyes,
                             "edit_region_xyxy": list(box), "source_size": list(frame.size),
                             "prompt_suffix": "Change the head and eyes into their quiet starting gaze. "
                                              "Keep the hands, clothing, table and room in their input positions."}
    if not re.search(r"拉远|后退|拉开|pull back|zoom out", instruction, re.IGNORECASE):
        return _handle(reference, instruction, width, height, source_description)
    with Image.open(reference) as original:
        frame = original.convert("RGB")
        ratio = min(width / frame.width, height / frame.height) * 0.72
        inner = frame.resize(
            (round(frame.width * ratio), round(frame.height * ratio)), Image.Resampling.LANCZOS
        )
    x = (width - inner.width) // 2
    y = round((height - inner.height) * 0.35)
    right, bottom = x + inner.width, y + inner.height

    # Keep the optical scale through the central subject. At the periphery a
    # monotone map carries existing lines and light to the edge without folding
    # a window frame or a chair back on itself.
    def edge_coordinates(length, origin, inner_length):
        band = max(1, round((inner_length - 1) * 0.12))
        core = np.array([band, 2 * band, inner_length - 1 - 2 * band, inner_length - 1 - band])
        source = np.r_[0, core, inner_length - 1]
        target = np.r_[0, origin + core, length - 1]
        coords = PchipInterpolator(target, source)(np.arange(length))
        return np.clip(np.rint(coords).astype(int), 0, inner_length - 1), band

    sx, bx = edge_coordinates(width, x, inner.width)
    sy, by = edge_coordinates(height, y, inner.height)
    base = Image.fromarray(np.asarray(inner)[sy[:, None], sx[None, :]])
    mask = Image.new("L", (width, height), 192)
    feather = max(4, round(min(width, height) * 0.035))
    ImageDraw.Draw(mask).rectangle((x + feather, y + feather, right - feather, bottom - feather), fill=0)
    mask = mask.filter(ImageFilter.GaussianBlur(feather))
    return (
        base,
        mask,
        {
            "method": "diffusion_outpaint",
            "placed_reference_xyxy": [x, y, right, bottom],
            "undistorted_core_xyxy": [x + 2 * bx, y + 2 * by, right - 2 * bx, bottom - 2 * by],
            "margin_initialization": "monotone peripheral texture map from each corresponding source edge",
            "relative_scale": 0.72,
            "feather_pixels": feather,
            "native_reference_mode": "vision reference; geometric latent carries the approved composition",
            "prompt_suffix": "Fill the newly visible margins with a natural continuation of the same room, "
            "surfaces and light. Preserve the number and identity of all people and objects.",
        },
    )


def _target_side(instruction, description):
    side = re.search(r"(?:画面|屏幕|镜头|观察者)([左右])", instruction)
    if side:
        return -1 if side[1] == "左" else 1
    hand = re.search(r"(?:自己|自身)的?([左右])手", instruction)
    if not hand:
        return None
    own = -1 if hand[1] == "左" else 1
    if re.search(r"背对镜头|背向镜头|背面", description):
        return own
    if re.search(r"正面|面向镜头|面对镜头|两只眼睛|正对镜头", description):
        return -own
    return None


def _surface_texture(rgb, remove, component, pad):
    """Fill the old loop from matching real texture at the same image height."""
    yy, xx = np.where(remove)
    H, W = remove.shape
    l, r = max(0, xx.min() - 3 * pad), min(W, xx.max() + 3 * pad + 1)
    t, b = max(0, yy.min() - pad), min(H, yy.max() + pad + 1)
    pixels = rgb.astype(np.int16)
    excluded = ndimage.binary_dilation(component | remove, iterations=1)
    # Estimate illumination horizontally so a table edge against clothing stays
    # at the same height. The visible surface inside the original loop remains
    # a valid donor even when we repaint the whole former footprint.
    available = (~ndimage.binary_dilation(component, iterations=pad * 2)).astype(float)
    sigma = (1.2, pad * 7.0)
    confidence = ndimage.gaussian_filter(available, sigma)
    light = np.stack(
        [
            ndimage.gaussian_filter(rgb[..., i] * available, sigma) / np.maximum(confidence, 1e-6)
            for i in range(3)
        ],
        axis=-1,
    )
    fine = pixels - ndimage.gaussian_filter(pixels.astype(float), (1.8, 1.8, 0))
    boundary = ndimage.binary_dilation(remove, iterations=3 * pad + 2) & ~excluded
    half = max(5, round((b - t) * 0.065))
    total = np.zeros((b - t, r - l, 3), float)
    weights = np.zeros((b - t, 1, 1), float)
    for middle in range(t, b + half, half):
        y0, y1 = max(t, middle - half), min(b, middle + half + 1)
        known = boundary[y0:y1, l:r]
        needed = remove[y0:y1, l:r]
        if not known.any() or not needed.any():
            continue
        reference = pixels[y0:y1, l:r][known]
        typical = np.median(reference, axis=0)
        best = None
        for dx in range(-l, W - r + 1, max(2, pad)):
            if not dx or np.any(excluded[y0:y1, l + dx : r + dx] & (needed | known)):
                continue
            patch = pixels[y0:y1, l + dx : r + dx]
            residual = reference - patch[known]
            bias = np.clip(np.median(residual, axis=0), -22, 22)
            color_distance = np.abs(patch[needed] + bias - typical).mean(axis=1)
            score = (
                np.minimum(np.abs(residual - bias), 70).mean()
                + 0.4 * np.abs(bias).mean()
                + 0.5 * np.quantile(color_distance, 0.8)
                + abs(dx) * 3 / W
            )
            if best is None or score < best[0]:
                best = (score, dx, bias)
        if best is None:
            continue
        _, dx, _ = best
        weight = (1 - np.abs(np.arange(y0, y1) - middle) / (half + 1))[:, None, None]
        total[y0 - t : y1 - t] += weight * np.clip(fine[y0:y1, l + dx : r + dx], -15, 15)
        weights[y0 - t : y1 - t] += weight
    plate = rgb.copy()
    selected = remove[t:b, l:r]
    replacement = np.uint8(np.clip(light[t:b, l:r] + total / np.maximum(weights, 1e-6), 0, 255))
    patch = plate[t:b, l:r]
    # Keep existing grain in the empty aperture and at its outer margin when
    # it agrees with the surface estimate. Replace opaque material completely.
    mismatch = np.abs(patch.astype(float) - replacement).mean(axis=2)
    blend = (selected * np.clip((mismatch - 3.0) / 18.0, 0.0, 1.0))[..., None]
    patch[:] = np.uint8(np.rint(patch * (1 - blend) + replacement * blend))
    return plate


def _handle(reference, instruction, width, height, description):
    if not re.search(r"柄|把手|handle", instruction, re.IGNORECASE) or not re.search(
        r"转向|转到|旋转|turn|rotate", instruction, re.IGNORECASE
    ):
        return None
    target_sign = _target_side(instruction, description)
    if target_sign is None:
        return None
    with Image.open(reference) as source:
        rgb = np.asarray(source.convert("RGB"))
    for zh, color in COLOR_NAMES.items():
        if zh not in description and color not in description.lower():
            continue
        _, soft = _colors(rgb, color)
        object_info = _object(soft)
        body = _shape(rgb, color, reference=True)
        if not object_info or not body:
            continue
        component, (l, t, r, b) = object_info
        holes, n = ndimage.label(ndimage.binary_fill_holes(component) & ~component)
        if not n:
            continue
        opening = holes == np.argmax(np.bincount(holes.ravel())[1:]) + 1
        yy, xx = np.where(opening)
        body_x = body[2][0]
        if len(xx) < max(20, 0.012 * (r - l) * (b - t)) or abs(xx.mean() - body_x) < 0.18 * (r - l):
            continue
        sign = -1 if xx.mean() < body_x else 1
        if sign == target_sign:
            return None
        break
    else:
        return None

    H, W = rgb.shape[:2]
    # Restrict the transform to the colored loop outside the vessel wall.
    pad = max(2, round(0.018 * (b - t)))
    join = int(xx.max() + pad if sign < 0 else xx.min() - pad)
    side = (np.arange(W) - join) * sign >= 0
    alpha = ndimage.binary_dilation(component, iterations=pad) & side[None, :]
    alpha = ndimage.gaussian_filter(alpha.astype(float), 0.8)
    box_mask = Image.fromarray(np.uint8(np.clip(alpha, 0, 1) * 255))
    box = box_mask.getbbox()
    if box is None:
        return None
    old_l, top, old_r, bottom = box
    needs_space = bool(re.search(r"空隙|间隙|不碰|不接触|gap", instruction, re.IGNORECASE))
    extension = 0.62 if needs_space else 1.0
    new_width = max(2, round((old_r - old_l) * extension))
    new_join = 2 * body_x - join
    new_left = round(new_join - (old_r - join) * extension)
    if new_left < 0 or new_left + new_width > W:
        return None
    old_handle = alpha > 0.08
    old_footprint = ndimage.binary_fill_holes(component) & side[None, :]
    remove = ndimage.binary_dilation(old_handle | old_footprint, iterations=pad * 2)
    # Infer the silhouette under each former attachment from the opposite edge.
    # Preserve original wall highlights inside that silhouette instead of copying
    # the opposite side's darker lighting to the original rim.
    axis = np.arange(W)
    far = component & ((axis - body_x) * sign < 0)[None, :]
    rows = np.flatnonzero(far.any(axis=1))
    if not len(rows):
        return None
    far_edge = [(np.flatnonzero(far[row])[-1] if sign < 0 else np.flatnonzero(far[row])[0]) for row in rows]
    wall = 2 * body_x - ndimage.gaussian_filter1d(np.interp(np.arange(H), rows, far_edge), 1.7)
    remove &= (axis[None, :] - wall[:, None]) * sign > 0
    if not remove.any():
        return None
    plate = _surface_texture(rgb, remove, component, pad)
    hint = Image.fromarray(plate)
    layer = Image.fromarray(np.dstack((rgb, np.uint8(alpha * 255)))).crop(box)
    layer = ImageOps.mirror(layer).resize((new_width, bottom - top), Image.Resampling.LANCZOS)
    hint.paste(layer, (new_left, top), layer.getchannel("A"))
    target = np.zeros((H, W), bool)
    target[top:bottom, new_left : new_left + new_width] = np.asarray(layer.getchannel("A")) > 20
    old_region = ndimage.binary_dilation(remove, iterations=pad * 3)
    target_region = ndimage.binary_dilation(target, iterations=pad * 3)
    # The preconditioned loop and emptied old footprint retain enough structure to
    # specify direction while the model samples material, outline, lighting and joints.
    # The cleared old footprint needs little repainting; leave more freedom at the
    # new attachment for the model to resolve the material and highlights.
    noise = ndimage.gaussian_filter(np.maximum(old_region * 0.24, target_region * 0.57), max(1, pad))
    mask = Image.fromarray(np.uint8(noise * 255))
    return (
        hint.resize((width, height), Image.Resampling.LANCZOS),
        mask.resize((width, height), Image.Resampling.LANCZOS),
        {
            "method": "local_loop_reorientation",
            "native_reference_mode": "vision reference; geometric latent carries the approved composition",
            "source_body_center_x": body_x,
            "source_handle_center_xy": [round(float(xx.mean()), 2), round(float(yy.mean()), 2)],
            "source_loop_bounds": list(box),
            "target_loop_bounds": [new_left, top, new_left + new_width, bottom],
            "target_side": "screen_right" if target_sign > 0 else "screen_left",
            "extension_scale": extension,
            "old_loop_fill": "same-height clean surface samples supply fine texture, local row illumination grades the fill; the opposite contour delimits the preserved original ceramic wall",
            "source_size": [W, H],
            "localized_color": color,
            "prompt_suffix": "Resolve the rotated loop as the single connected handle of the existing vessel. "
            "Restore the surface where the old loop used to be; leave the fingers in place.",
        },
    )


def condition(workflow, guide, mask):
    # Keep the user's selected image in the native vision encoder. In a spatial
    # edit, the VAE latent should describe the requested target geometry; adding
    # the old full-frame reference latent as well recreates the original layout.
    workflow["6"]["inputs"].pop("vae", None)
    workflow.update(
        {
            "10": {"class_type": "LoadImage", "inputs": {"image": guide}},
            "11": {
                "class_type": "VAEEncodeTiled",
                "inputs": {
                    "pixels": ["10", 0],
                    "vae": ["4", 0],
                    "tile_size": 512,
                    "overlap": 64,
                    "temporal_size": 64,
                    "temporal_overlap": 8,
                },
            },
            "12": {"class_type": "LoadImage", "inputs": {"image": mask}},
            "13": {"class_type": "ImageToMask", "inputs": {"image": ["12", 0], "channel": "red"}},
            "14": {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["11", 0], "mask": ["13", 0]}},
        }
    )
    workflow["8"]["inputs"]["latent_image"] = ["14", 0]
