"""Check a generated single-camera opening for visibly duplicated image panels."""
import re

import numpy as np
from PIL import Image
from scipy import ndimage

from .prop_match import COLOR_NAMES, _colors, _object, _shape


def _corr(a, b):
    a, b = a - a.mean(), b - b.mean()
    return float((a*b).sum() / max(1., np.sqrt((a*a).sum() * (b*b).sum())))


def _panel_pair(first, second):
    panels = [np.asarray(Image.fromarray(x.astype("uint8")).resize((96,72), Image.Resampling.BILINEAR),
                         dtype=np.float32) for x in (first, second)]
    a, b = [x.mean(axis=2) for x in panels]
    global_corr = _corr(a,b)
    if global_corr < .66:
        return None
    matches = []
    for iy, y in enumerate((15,36,57)):
        for ix, x in enumerate((19,48,77)):
            target = a[y-7:y+8,x-9:x+10]
            if target.std() < 10 or np.abs(np.diff(target,axis=1)).mean() < 1.2:
                continue
            color = panels[0][y-7:y+8,x-9:x+10].mean(axis=(0,1))
            best = -1.
            for dy in range(-6,7,2):
                for dx in range(-8,9,2):
                    other = panels[1][y-7+dy:y+8+dy,x-9+dx:x+10+dx]
                    color_error = float(np.abs(other.mean(axis=(0,1))-color).mean())
                    score = _corr(target, other.mean(axis=2)) - max(0.,color_error-20)/100
                    best = max(best, score)
            if best >= .80:
                matches.append((iy,ix))
    if (len(matches) < 6 or len({r for r,_ in matches}) < 3
            or len({c for _,c in matches}) < 3 or (1,1) not in matches):
        return None
    return dict(layout_correlation=round(global_corr,4), matched_regions=matches)


def _repeated_panels(rgb):
    h, w = rgb.shape[:2]
    if min(h, w) < 40:
        return None
    diff = np.abs(np.diff(rgb, axis=0)).mean(axis=2)
    energy = diff.mean(axis=1)
    baseline = max(3., .7*np.quantile(energy,.90))
    # Each candidate needs its own strong separator and enough repeated texture
    # in every adjacent pair. The minimum panel size bounds the useful search.
    for count in range(h//24,1,-1):
        height = h/count
        cuts = [0]
        seams = []
        for i in range(1,count):
            center = round(i*height)
            radius = max(2,round(.10*height))
            near = np.arange(center-radius,center+radius)
            y = int(near[np.argmax(energy[near])])
            around = np.r_[energy[y-9:y-2],energy[y+3:y+10]]
            contrast = float(energy[y] / max(baseline,np.median(around)))
            fraction = float((diff[y] > 18).mean())
            if contrast < 2.5 or fraction < .47:
                break
            cuts.append(y+1)
            seams.append(dict(at=round((y+1)/h,4),contrast=round(contrast,3),
                              changed_width_fraction=round(fraction,3)))
        if len(seams) != count-1:
            continue
        cuts.append(h)
        pairs=[]
        for a,b,c in zip(cuts,cuts[1:],cuts[2:]):
            match = _panel_pair(rgb[a:b],rgb[b:c])
            if not match:
                break
            pairs.append(match)
        if len(pairs)==count-1:
            return dict(panel_count=count, seams=seams, adjacent_pairs=pairs)
    return None


def _observed_handle(frame, color):
    rgb = np.asarray(frame)
    body = _shape(rgb,color,reference=True)
    if not body:
        return None
    centers = []
    for threshold in _colors(rgb,color):
        found = _object(threshold)
        if not found:
            return None
        component,(l,t,r,b) = found
        holes,count = ndimage.label(ndimage.binary_fill_holes(component) & ~component)
        if not count:
            return None
        sizes = np.bincount(holes.ravel())[1:]
        yy,xx = np.where(holes == sizes.argmax()+1)
        cx = float(body[2][0])
        if len(xx)<max(20,.012*(r-l)*(b-t)) or abs(xx.mean()-cx)<.19*(r-l):
            return None
        centers.append(float(xx.mean()-cx))
    if centers[0]*centers[1] <= 0:
        return None
    return {"observed":"right" if centers[0]>0 else "left",
            "hole_offsets_px":[round(x,2) for x in centers],"body_center_x":round(float(body[2][0]),2)}


def assess(image, expected_side=None, prop=""):
    result = {"rejected":False}
    with Image.open(image) as src:
        frame = src.convert("RGB")
    for limit in (192,384):
        thumb = frame.copy()
        thumb.thumbnail((limit,limit),Image.Resampling.BOX)
        rgb = np.asarray(thumb,dtype=np.float32)
        for axis,axis_rgb in (("top_bottom",rgb),("left_right",rgb.transpose(1,0,2))):
            repeat = _repeated_panels(axis_rgb)
            if repeat:
                result.update(rejected=True,reason="duplicated_panels",axis=axis,**repeat)
                return result
        if max(frame.size) <= limit:
            break
    if expected_side and re.search(r"杯|mug|cup", prop, re.I):
        colors = [v for zh,v in COLOR_NAMES.items() if zh in prop or re.search(r"\b"+v+r"\b", prop,re.I)]
        if len(colors)==1:
            frame.thumbnail((640,640),Image.Resampling.LANCZOS)
            obs=_observed_handle(frame,colors[0])
            result["handle"] = dict(expected=expected_side,color=colors[0],observation=obs)
            if obs and obs["observed"] != expected_side:
                result.update(rejected=True,reason="handle_on_opposite_screen_side")
    return result
