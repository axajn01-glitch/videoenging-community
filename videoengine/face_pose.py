"""Local CPU checks of a selected face's mouth pose for image conditioning."""
from functools import lru_cache
import hashlib
import importlib.util
from pathlib import Path
import os
import uuid

import numpy as np
from PIL import Image
from scipy import ndimage

from .paths import CACHE_ROOT


WEIGHTS = Path(__file__).resolve().parents[1] / "third_party/facepose/mediapipe_face_fp32.safetensors"
WEIGHTS_SHA256 = "a98c4806081d40eba35102a0f6dc0000c2e1388b72cf24e691703d0605bd888a"
LANDMARKER = CACHE_ROOT / "h3-first-frame/runtime/ComfyUI/comfy_extras/mediapipe/face_landmarker.py"
# Outer vermilion border, MediaPipe FaceMesh v2 landmark indices.
LIPS = [61,185,40,39,37,0,267,269,270,409,291,375,321,405,314,17,84,181,91,146]


@lru_cache(maxsize=1)
def _model():
    import torch
    from safetensors.torch import load_file

    with WEIGHTS.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != WEIGHTS_SHA256:
            raise ValueError("本地嘴部姿态检测组件校验失败。")
    spec = importlib.util.spec_from_file_location("ve_mediapipe_face", LANDMARKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = load_file(str(WEIGHTS), device="cpu")
    state = {k: v for k, v in data.items() if k.startswith(("mesh.", "blendshapes."))}
    for key, value in data.items():
        if key.startswith("detector_short."):
            state["detector." + key.partition(".")[2]] = value
        elif key.startswith("detector_full."):
            state[key] = value
    net = module.FaceLandmarker(device="cpu", dtype=torch.float32, detector_variant="both").eval()
    net.load_state_dict(state, strict=True)
    return net


def _rgb(image):
    if isinstance(image, (str, Path)):
        with Image.open(image) as src:
            return np.asarray(src.convert("RGB"))
    if isinstance(image, Image.Image):
        return np.asarray(image.convert("RGB"))
    arr = np.asarray(image)
    if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError("Expected RGB uint8 image.")
    return arr


def _lips_patch(rgb, xy, axis, down, width):
    """Measure a coherent light/dark stripe inside the actual landmark-defined lips."""
    from PIL import ImageDraw

    # All distances below are normalized by this face's projected mouth width.
    # The brightest object elsewhere in the face/window cannot enter this test.
    unit = 64
    corners_mid = .5*(xy[61]+xy[291])
    y, x = np.mgrid[-40:41, -54:55]
    pts = corners_mid + (x[...,None]*axis + y[...,None]*down)*width/unit
    coords = [pts[...,1],pts[...,0]]
    channels = [ndimage.map_coordinates(rgb[...,i].astype(float),coords,order=1,mode="nearest") for i in (1,2)]
    tone = ndimage.gaussian_filter(.6*channels[0]+.4*channels[1],.9)
    lip = xy[LIPS]-corners_mid
    outline = np.stack([lip@axis*unit/width+54,lip@down*unit/width+40],axis=1)
    poly = Image.new("L", (tone.shape[1],tone.shape[0]))
    ImageDraw.Draw(poly).polygon([tuple(p) for p in outline], fill=255)
    area = np.asarray(poly)>0
    light, dark = 0, 0
    for gap in (4,7,10):
        a,b=np.roll(tone,gap,axis=0),np.roll(tone,-gap,axis=0)
        # Enamel can appear warm in sunlight. Detect its local contrast with
        # both surrounding lips; a closed lip line has the opposite polarity.
        for positive in (True,False):
            band = ((tone-a>15)&(tone-b>15)) if positive else ((a-tone>14)&(b-tone>14))
            lab, _ = ndimage.label(band & area)
            for sl in ndimage.find_objects(lab):
                if sl is None or sl[0].stop-sl[0].start < 2:
                    continue
                extent = sl[1].stop-sl[1].start
                if positive:light=max(light,extent)
                else:dark=max(dark,extent)
    return light/unit, dark/unit


def _assess(rgb, faces):
    result = {"face_count":len(faces),"trusted":False,"mouth_state":"unknown","closed":False,
              "smile_score":None}
    if len(faces)!=1:
        result["reason"]="single_face_required"
        return result
    f=faces[0]
    xy=np.asarray(f["landmarks_xy"],dtype=float)
    if xy.shape!=(478,2) or not np.isfinite(xy).all():
        result["reason"]="invalid_landmarks"
        return result
    w,h=rgb.shape[1],rgb.shape[0]
    width=float(np.linalg.norm(xy[291]-xy[61]))
    eye_width=float(np.linalg.norm(xy[263]-xy[33]))
    face_score=float(f["score"])
    result.update(detector_score=round(face_score,5),mouth_width_px=round(width,2),
                  mouth_corners_xy=xy[[61,291]].round(2).tolist(),image_size=[w,h])
    lips=xy[LIPS]
    if (face_score < .65 or width < 15 or eye_width < 12 or width < .25*eye_width or
            min(lips[:,0])<2 or min(lips[:,1])<2 or max(lips[:,0])>=w-2 or max(lips[:,1])>=h-2):
        result["reason"]="mouth_small_clipped_or_oblique"
        return result
    axis=(xy[291]-xy[61])/width
    down=np.array([-axis[1],axis[0]])
    if (xy[152]-xy[168])@down<0:down=-down
    eyes=(xy[263]-xy[33])/eye_width
    oblique=float(abs((xy[4]-(xy[33]+xy[263])*.5)@eyes)/eye_width)
    if oblique>1.40:
        result["reason"]="extreme_profile"
        return result
    gap=float(max(0,(xy[14]-xy[13])@down)/width)
    light,dark=_lips_patch(rgb,xy,axis,down,width)
    bs=f["blendshapes"]
    smile=float(max(bs["mouthSmileLeft"],bs["mouthSmileRight"]))
    press=float(max(bs["mouthPressLeft"],bs["mouthPressRight"]))
    seam_mid=(xy[13]+xy[14])*.5
    elevation=float((seam_mid-(xy[61]+xy[291])*.5)@down/width)
    result.update(gap_ratio=round(gap,4),mouth_open=round(gap,4),
                  tooth_band_ratio=round(light,4),lip_line_ratio=round(dark,4),
                  corner_elevation_ratio=round(elevation,4),smile_score=round(smile,5),
                  press_score=round(press,5),obliqueness=round(oblique,4))
    if max(light,dark)<.15:
        result["reason"]="insufficient_visible_lip_structure"
    elif gap>=.18 or (light>=.44 and gap>=.09):
        result.update(trusted=True,mouth_state="open",reason="visible_opening_or_tooth_band")
    elif gap<=.09 and light<=.14 and dark>=.25:
        result.update(trusted=True,mouth_state="closed",closed=True,reason="narrow_seam_without_broad_tooth_band")
    else:
        result["reason"]="seam_or_teeth_uncertain"
    return result


def _faces(images):
    import torch
    with torch.inference_mode():
        return _model().detect_batch(images, num_faces=3)


def _record(rgb, faces):
    record = _assess(rgb, faces)
    record["state"] = record["mouth_state"]
    return record


def measure(image):
    """Return CPU mesh and local contrast measurements for one RGB frame, path or PIL image."""
    rgb = _rgb(image)
    return _record(rgb, _faces([rgb])[0])


def _write_image(rgb, dest):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.name + "." + uuid.uuid4().hex + ".partial")
    try:
        Image.fromarray(rgb).save(temp, format="PNG")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    with dest.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _lift_corners(rgb, xy, strength=1.):
    """Move the two closed lip corners up and out with a compact, smooth pixel warp."""
    left, right = xy[[61,291]]
    width = float(np.linalg.norm(right-left))
    along = (right-left)/width
    down = np.array([-along[1], along[0]])
    if (xy[152]-xy[168]) @ down < 0:
        down = -down
    # Normalise to face/chin orientation, not the x/y axes of the photograph.
    lift = .14 * width * strength
    spread = .045 * width * strength
    shifts = [-lift*down - spread*along, -lift*down + spread*along]
    centres = np.stack([left, right]) + shifts
    radius = .67 * width
    x0, y0 = np.maximum(0, np.floor(centres.min(axis=0)-radius).astype(int))
    x1, y1 = np.minimum([rgb.shape[1],rgb.shape[0]], np.ceil(centres.max(axis=0)+radius+1).astype(int))
    yy, xx = np.mgrid[y0:y1,x0:x1]
    dx = np.zeros_like(xx,dtype=float)
    dy = dx.copy()
    for (cx,cy), shift in zip(centres,shifts):
        d2 = ((xx-cx)**2+(yy-cy)**2) / radius**2
        weight = np.maximum(0,1-d2)**3
        dx += shift[0]*weight
        dy += shift[1]*weight
    warped=rgb.copy()
    for c in range(3):
        warped[y0:y1,x0:x1,c]=ndimage.map_coordinates(rgb[...,c],[yy-dy,xx-dx],order=1,mode="nearest")
    return warped, (x0,y0,x1,y1), lift


def _close_narrow_seam(rgb, xy):
    """Close a small uncertain highlight using neighbouring real lower-lip pixels."""
    corners = xy[[61,291]]
    w = float(np.linalg.norm(corners[1]-corners[0]))
    along = (corners[1]-corners[0])/w
    down = np.array([-along[1],along[0]])
    if (xy[152]-xy[168]) @ down < 0:down=-down
    mid=corners.mean(axis=0)
    contour=(xy[LIPS]-mid)@along
    s0,s1=float(min(contour)),float(max(contour))
    along_sample=np.arange(np.floor(s0),np.ceil(s1)+1)
    normal_sample=np.arange(-round(.20*w),round(.30*w)+1)
    pts=mid+along_sample[None,:,None]*along+normal_sample[:,None,None]*down
    tone=.60*rgb[...,1]+.40*rgb[...,2]
    luminance=ndimage.map_coordinates(tone,[pts[...,1],pts[...,0]],order=1,mode="nearest")
    # The outer lip contour and deepest seam localise the narrow slit even
    # when a profile hides part of the mesh's far-side landmarks.
    seam=ndimage.median_filter(normal_sample[np.argmin(luminance,axis=0)],size=3,mode="nearest")
    l,t=np.maximum([0,0],np.floor(xy[LIPS].min(axis=0)-.5*w).astype(int))
    r,b=np.minimum([rgb.shape[1],rgb.shape[0]],np.ceil(xy[LIPS].max(axis=0)+.5*w).astype(int)+1)
    y,x=np.mgrid[t:b,l:r]
    sx=(x-mid[0])*along[0]+(y-mid[1])*along[1]
    sy=(x-mid[0])*down[0]+(y-mid[1])*down[1]-np.interp(sx,along_sample,seam)
    xfade=np.clip((sx-s0)/(.13*w),0,1)*np.clip((s1-sx)/(.13*w),0,1)
    yfade=np.clip(1-np.maximum(sy,0)/(.7*w),0,1)**2
    # Sample across the narrow highlight below the dark seam. The lip
    # surface has the original texture/colour, and no pixels are invented.
    offset=.19*w*xfade*yfade*np.clip(sy+.15,0,1)
    out=rgb.copy()
    for c in range(3):
        out[t:b,l:r,c]=ndimage.map_coordinates(rgb[...,c],[y+offset*down[1],x+offset*down[0]],order=1,mode="nearest")
    return out, [int(l),int(t),int(r),int(b)]


def closed_smile_guide(source, dest):
    """Produce a conditioning image only if its lip closure and corner change can be verified."""
    rgb = _rgb(source)
    faces = _faces([rgb])[0]
    before = _record(rgb, faces)
    if before["state"]=="open" or before.get("gap_ratio") is None:
        return None
    xy=np.asarray(faces[0]["landmarks_xy"],dtype=float)
    corrected=rgb
    seam_box=None
    if before["state"]!="closed":
        if not (before["gap_ratio"]<=.09 and before["tooth_band_ratio"]<=.30 and before["lip_line_ratio"]>=.5):
            return None
        corrected,seam_box=_close_narrow_seam(rgb,xy)
    changed, box, lift = _lift_corners(corrected, xy)
    after = measure(changed)
    if after["state"] != "closed" or (after["corner_elevation_ratio"]<before["corner_elevation_ratio"]+.01
                                     and after["smile_score"]<before["smile_score"]+.005):
        return None
    return {"method":"local_closed_lip_corner_lift","source":before,"guide":after,
            "source_rgb_sha256":hashlib.sha256(rgb.tobytes()).hexdigest(),
            "corner_roi_xyxy":list(map(int,box)),"seam_closure_roi_xyxy":seam_box,
            "requested_corner_lift_px":round(lift,2),
            "sha256":_write_image(changed,dest)}


def choose_closed_reference(prior_video, dest):
    """Choose a demonstrably changed, closed lip pose from this take's decoded frames."""
    import av

    chosen = None
    initial = None
    with av.open(str(prior_video)) as movie:
        stream = movie.streams.video[0]
        fps = float(stream.average_rate)
        stride = max(1,round(.18*fps))
        # Sample modest chunks; CPU memory also belongs to the main workbench.
        chunk=[]
        def examine(items):
            nonlocal initial,chosen
            batch = _faces([rgb for _,rgb in items])
            for (index,rgb), faces in zip(items,batch):
                record = _record(rgb,faces)
                if index==0:
                    initial=record
                    continue
                if (not initial or initial.get("mouth_width_px") is None or record["state"]!="closed"
                        or initial.get("smile_score") is None):
                    continue
                # Require a stable shot, and a detectable expression change.
                # No other project's frame ever enters this search.
                corners=np.asarray(record["mouth_corners_xy"])
                old=np.asarray(initial["mouth_corners_xy"])
                shift=np.linalg.norm(corners.mean(axis=0)-old.mean(axis=0))
                ratio=record["mouth_width_px"]/initial["mouth_width_px"]
                if shift>initial["mouth_width_px"]*.80 or not .70<=ratio<=1.50:
                    continue
                smile_gain=record["smile_score"]-initial["smile_score"]
                press_gain=record["press_score"]-initial["press_score"]
                elevation_gain=record["corner_elevation_ratio"]-initial["corner_elevation_ratio"]
                if smile_gain<.012 or max(elevation_gain,press_gain)<.025:
                    continue
                score=smile_gain+.15*max(0,press_gain)+.12*max(0,elevation_gain)
                if chosen is None or score>chosen[0]:
                    chosen=(score,index,rgb,record)
        for i,frame in enumerate(movie.decode(stream)):
            if i%stride:continue
            chunk.append((i,frame.to_ndarray(format="rgb24")))
            if len(chunk)==6:
                examine(chunk)
                chunk=[]
        if chunk:examine(chunk)
    if chosen is None:
        return None
    score,i,rgb,record=chosen
    with Path(prior_video).open("rb") as f:
        digest=hashlib.file_digest(f,"sha256").hexdigest()
    return {"method":"same_take_observed_closed_lip_change","source_video_sha256":digest,"source_frame":i,
            "source_fps":fps,"time_s":round(i/fps,4),"source":initial,"guide":record,
            "score":round(float(score),5),"sha256":_write_image(rgb,dest)}


def _expression_face(rgb, native=False):
    """Localise the lips in the model input. Reject cheek, window and rear-head mesh fits."""
    height, width = rgb.shape[:2]
    scale = 1. if native else min(2., 1280 / max(height, width))
    sample = np.asarray(Image.fromarray(rgb).resize((round(width*scale), round(height*scale)), Image.Resampling.LANCZOS))
    faces = _faces([sample])[0]
    if len(faces) != 1:
        return None
    face = faces[0].copy()
    xy = np.asarray(face["landmarks_xy"], dtype=float) / scale
    eyes = xy[[33,263]]
    eye_line = eyes[1] - eyes[0]
    mouth_line = xy[291] - xy[61]
    eye_width, lip_width = np.linalg.norm(eye_line), np.linalg.norm(mouth_line)
    if eye_width < 10 or lip_width < 9 or face["score"] < .68:
        return None
    horizontal = eye_line / eye_width
    if horizontal[0] < .80 or mouth_line @ horizontal < .75 * lip_width:
        return None
    # Both mouth edges must be below the nose and above the chin on this face.
    nose, chin = xy[4], xy[152]
    if not nose[1] + .06 * eye_width < xy[13,1] <= xy[14,1] + 1 < chin[1]:
        return None
    if min(xy[LIPS,0]) < 2 or max(xy[LIPS,0]) >= width-2 or min(xy[LIPS,1]) < 2 or max(xy[LIPS,1]) >= height-2:
        return None
    record = _record(sample, faces)
    if record.get("gap_ratio") is None or record["reason"] == "insufficient_visible_lip_structure":
        return None
    face["landmarks_xy"] = xy
    yaw = float((nose-eyes.mean(0)) @ horizontal / eye_width)
    return xy, record, yaw


def _mouth_pair(rgb, xy, phases=(0.,1.)):
    """Reposition the subject's own vermilion surfaces around a closed seam in two conditioning stills."""
    width = np.linalg.norm(xy[291] - xy[61])
    axis = (xy[291] - xy[61]) / width
    down = np.array([-axis[1], axis[0]])
    if (xy[152]-xy[168]) @ down < 0:
        down = -down
    origin = .5 * (xy[13] + xy[14])
    uv = np.stack(((xy-origin) @ axis, (xy-origin) @ down), axis=1)
    upper = .47*uv[[78,191,80,81,82,13,312,311,310,415,308]] + .53*uv[[61,185,40,39,37,0,267,269,270,409,291]]
    lower = .46*uv[[78,95,88,178,87,14,317,402,318,324,308]] + .54*uv[[61,146,91,181,84,17,314,405,321,375,291]]
    relative_mid = (0-uv[61,0])/width
    visible = [uv[61,0], uv[291,0]]
    if relative_mid < .15 or relative_mid > .85:
        side = slice(5,None) if relative_mid < .15 else slice(None,6)
        upper, lower = upper[side], lower[side]
        visible = [uv[291,0] if relative_mid < .15 else uv[61,0]]
    u = np.arange(np.floor(uv[LIPS,0].min()-width), np.ceil(uv[LIPS,0].max()+width)+1)
    def interpolate(points):
        ordered = points[np.argsort(points[:,0])]
        return np.interp(u, ordered[:,0], ordered[:,1])
    upper, lower = interpolate(upper), interpolate(lower)
    v = np.arange(np.floor(upper.min()-.5*width), np.ceil(lower.max()+.5*width)+1)
    points = origin + u[None,:,None]*axis + v[:,None,None]*down
    tone = .6*rgb[...,1]+.4*rgb[...,2]
    strip = ndimage.map_coordinates(tone, [points[...,1],points[...,0]], order=1, mode="nearest")
    gradient = np.gradient(ndimage.gaussian_filter(strip, max(.6,.035*width)), axis=0)
    mid = .5*(upper+lower)
    aperture = np.clip((lower-upper-.08*width)/(.24*width),0,1)
    def border(predicted, sign):
        delta = v[:,None] - predicted
        score = sign*gradient - .35*abs(delta)
        score[(abs(delta)>.28*width) | (sign*(v[:,None]-mid)>=-.025*width)] = -1e4
        edge = v[np.argmax(score,axis=0)] - sign*.058*width
        return ndimage.gaussian_filter1d(predicted*(1-aperture) + aperture*edge, .12*width)
    upper, lower = border(upper,1), border(lower,-1)
    seam = ndimage.gaussian_filter1d(.52*upper+.48*lower,.33*width)
    l,t = np.maximum([0,0],np.floor(xy[LIPS].min(axis=0)-width*2).astype(int))
    r,b = np.minimum([rgb.shape[1],rgb.shape[0]],np.ceil(xy[LIPS].max(axis=0)+width*2).astype(int))
    yy,xx = np.mgrid[t:b,l:r]
    sx = (xx-origin[0])*axis[0] + (yy-origin[1])*axis[1]
    sy = (xx-origin[0])*down[0] + (yy-origin[1])*down[1]
    top, bottom = np.interp(sx,u,upper), np.interp(sx,u,lower)
    xdist = np.maximum(0,np.maximum(u[0]+width-sx,sx-(u[-1]-width)))
    xfade = np.clip(1-xdist/width,0,1)**2
    # An open smile already has elevated commissures. Locate the resting level
    # perpendicular to the forehead-to-chin direction before asking for a new rise.
    vertical = xy[152]-xy[168]
    vertical = vertical / np.linalg.norm(vertical)
    if vertical @ down < .55:
        return None
    middle = np.interp(0.,u,seam)
    relaxation = np.zeros_like(u)
    corner_weight = np.zeros_like(u)
    for c in visible:
        radial = np.exp(-((u-c)/(.70*width))**2)
        level = middle - c*(axis @ vertical)/(down @ vertical)
        relaxation += np.clip(level-np.interp(c,u,seam),0,.32*width)*radial
        corner_weight += radial
    poses, checks = [], []
    for phase in phases:
        final_line = seam + relaxation - phase*.17*width*corner_weight
        line = np.interp(sx,u,final_line)
        shift = np.where(sy < line,top-line,bottom-line)
        shift *= xfade*np.exp(-((sy-line)/width)**2)
        out = rgb.copy()
        for ch in range(3):
            out[t:b,l:r,ch] = ndimage.map_coordinates(rgb[...,ch], [yy+shift*down[1],xx+shift*down[0]],order=1,mode="nearest")
        # Read the contrast from the actual output pixels along the visible seam.
        columns = (u >= min(visible+[0])+.06*width) & (u <= max(visible+[0])-.06*width)
        if np.count_nonzero(columns) < 5:
            return None
        us = u[columns]
        offsets = np.arange(-4,5)*max(.6,.042*width)
        p = origin+us[None,:,None]*axis+(final_line[columns]+offsets[:,None])[...,None]*down
        values = ndimage.map_coordinates(.6*out[...,1]+.4*out[...,2],[p[...,1],p[...,0]],order=1,mode="nearest")
        centre = values[3:6].min(axis=0)
        trough = np.minimum(values[:2].mean(axis=0),values[-2:].mean(axis=0))-centre
        enamel = values[3:6].max(axis=0)-np.maximum(values[:2].mean(axis=0),values[-2:].mean(axis=0))
        evidence = dict(dark_seam_fraction=round(float(np.mean(trough>3)),4),
                        bright_band_fraction=round(float(np.mean(enamel>12)),4),
                        seam_profile_xy=(origin+us[:,None]*axis+final_line[columns,None]*down).round(2).tolist())
        if phase in (0.,1.) and (evidence["dark_seam_fraction"] < .45 or evidence["bright_band_fraction"] > .20):
            return None
        poses.append(out)
        checks.append(evidence)
    return poses, dict(roi_xyxy=list(map(int,(l,t,r,b))),opening=checks[0],endpoint=checks[-1],
                       neutral_corner_relaxation_px=round(float(np.max(relaxation)),2),
                       corner_lift_px=round(float(.17*width),2), sha256_source_rgb=hashlib.sha256(rgb.tobytes()).hexdigest())


def timed_smile_pair(frame, prior, dest):
    """Find a visible same-take neutral face first, retaining the exact decoded source of both guides."""
    import av
    from .recovery import digest

    rgb = _rgb(frame)
    original = _expression_face(rgb)
    candidates = []
    def add(image, observation, index=None):
        if observation is None:
            return
        xy, m, yaw = observation
        if original and abs(original[2])>.22 and original[2]*yaw <= 0:
            return
        if m["state"]=="closed" and m["smile_score"]<.20 and m["press_score"]<.30:
            rank = 0
        elif m["gap_ratio"]<=.09 and m["tooth_band_ratio"]<=.30 and m["lip_line_ratio"]>=.50 and m["smile_score"]<.20:
            rank = 1
        elif (m["state"]=="open" and .13 < m["gap_ratio"] < 1 and m["tooth_band_ratio"]>=.30
              and m["lip_line_ratio"]>=.35 and xy[14,1]>xy[13,1]):
            rank = 2
        else:
            return
        order = (rank, index is not None, m["gap_ratio"], m["smile_score"])
        candidates.append((order, image, xy, m, index))
    add(rgb,original)
    add(rgb,_expression_face(rgb,native=True))
    if prior is not None and not (candidates and candidates[0][0][0]==0):
        with av.open(str(prior)) as clip:
            fps = float(clip.streams.video[0].average_rate)
            stride = max(1,round(fps*.18))
            previous_thumb = None
            for i,fr in enumerate(clip.decode(video=0)):
                if i%stride:
                    continue
                image = fr.to_ndarray(format="rgb24")
                thumb = np.asarray(Image.fromarray(image).resize((48,64)),float)
                if previous_thumb is None:
                    anchor = np.asarray(Image.fromarray(rgb).resize((48,64)),float)
                    if float(np.abs(thumb-anchor).mean())>16:
                        break
                elif float(np.abs(thumb-previous_thumb).mean())>32:
                    break
                previous_thumb = thumb
                add(image,_expression_face(image),i)
    for order,source,xy,record,index in sorted(candidates,key=lambda item:item[0]):
        opening, endpoint = dest/"performance-opening.png", dest/"response-pose.png"
        if order[0] in (0,1):
            neutral = source
            if order[0]==1:
                neutral, _ = _close_narrow_seam(source,xy)
            if measure(neutral)["state"] != "closed":
                continue
            guide = closed_smile_guide(source,endpoint)
            if guide is None:
                continue
            method = "closed_reference_corner_lift"
        else:
            pair = _mouth_pair(source,xy)
            if pair is None:
                continue
            (neutral,smile), guide = pair
            _write_image(smile,endpoint)
            method = "local_lip_closure_and_corner_lift"
        _write_image(neutral,opening)
        evidence = dict(method=method, source_frame=index, source_observation=record,
                        source_rgb_sha256=hashlib.sha256(source.tobytes()).hexdigest(),
                        opening_sha256=digest(opening),endpoint_sha256=digest(endpoint),guide=guide)
        evidence["source_landmarks_xy"] = xy.tolist()
        if index is not None:
            evidence.update(source_video_sha256=digest(prior),source_fps=fps)
        return opening, endpoint,evidence
    return None

