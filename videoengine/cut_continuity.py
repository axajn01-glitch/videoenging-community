"""Use a real displayed cut frame, optionally reframed to the next registered camera size."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage, signal

from . import editing, storyboard_frames
from .recovery import digest, write_json


_DISCONTINUITY = re.compile(
    r"闪回|回忆(?:中|画面|镜头)|切入回忆|回到过去|梦境|转场到|时间跳[跃转]|数[日年月]后|"
    r"反打|反拍|反向机位|越轴|视角切换|切换视角|镜像构图|flashback|flash-forward|reverse[ -](?:angle|shot)|"
    r"counter[ -]?shot|cutaway|opposite side of the axis|time jump", re.I)


def _continuous(previous, current):
    if not storyboard_frames.same_scene(previous, current):
        return False
    return not any(_DISCONTINUITY.search(str(current.get(k) or ""))
                   for k in ("confirmed_shot","framing","camera","retake_instruction"))


def _correlation(x,y):
    if min(x.std(),y.std()) <= 1:
        return 0.
    return float(np.corrcoef(x.ravel(),y.ravel())[0,1])


def _structure(image, size, smooth=False):
    with Image.open(image) as im:
        gray=np.asarray(im.convert("L").resize(size,Image.Resampling.BOX),dtype=np.float32)
    if smooth:
        gray=ndimage.gaussian_filter(gray,.85)
    gy,gx=np.gradient(gray)
    energy=np.hypot(gx,gy)
    return np.minimum(energy,40) if smooth else energy


def same_camera(previous, current, previous_image, next_image):
    if not _continuous(previous,current):
        return False
    if storyboard_frames.framing_family(previous) != storyboard_frames.framing_family(current):
        return False
    a,b=(_structure(p,(64,80)) for p in (previous_image,next_image))
    edge=np.ones(a.shape,dtype=bool)
    edge[12:-12,12:-12]=False
    return _correlation(a,b)>=.45 and _correlation(a[edge],b[edge])>=.45


def _local_sums(a,h,w):
    integral=np.pad(np.cumsum(np.cumsum(a.astype(float),axis=0),axis=1),((1,0),(1,0)))
    return integral[h:,w:]-integral[:-h,w:]-integral[h:,:-w]+integral[:-h,:-w]


def _register_tighter(previous,current,opening,planned):
    """Find the actual new composition in the old opening, in the same orientation."""
    if not _continuous(previous,current):
        return None
    old,new=storyboard_frames.framing(previous),storyboard_frames.framing(current)
    if old is None or new is None or new<=old:
        return None
    size=(120,160)
    a,b=(_structure(p,size,True) for p in (opening,planned))
    H,W=a.shape
    best=None
    for fraction in np.linspace(.46,.91,25):
        h,w=round(H*fraction),round(W*fraction)
        template=np.asarray(Image.fromarray(b).resize((w,h),Image.Resampling.BOX))
        tc=template-template.mean()
        norm=float(np.sum(tc*tc))
        if norm < w*h:
            continue
        cross=signal.correlate(a,tc,mode="valid",method="fft")
        variance=np.maximum(_local_sums(a*a,h,w)-_local_sums(a,h,w)**2/(w*h),1e-6)
        scores=cross/np.sqrt(variance*norm)
        y,x=np.unravel_index(np.argmax(scores),scores.shape)
        score=float(scores[y,x])
        if score<.62 or (best and score<=best["score"]):
            continue
        region=a[y:y+h,x:x+w]
        quadrants=[_correlation(aa,bb) for ra,rb in zip(np.array_split(region,2),np.array_split(template,2))
                   for aa,bb in zip(np.array_split(ra,2,axis=1),np.array_split(rb,2,axis=1))]
        if min(quadrants)<.40 or sum(s>=.55 for s in quadrants)<3:
            continue
        best=dict(score=score,grid_size=[W,H],grid_xywh=[int(x),int(y),w,h],
                  quadrants=[round(s,4) for s in quadrants])
    return best


def _faces_in_frame(image):
    """Locate actual face extents; reflections and competing faces can share a window."""
    from . import face_pose
    pixels=np.asarray(image.convert("RGB"))
    h,w=pixels.shape[:2]
    result=[]
    for face in face_pose._faces([pixels])[0]:
        box=np.asarray(face["bbox_xyxy"],float)
        if (float(face["score"])>=.50 and box.shape==(4,) and np.isfinite(box).all()
                and min(box[2:]-box[:2])>=20 and box[2]>0 and box[3]>0 and box[0]<w and box[1]<h):
            result.append(box.tolist())
    return result


def _crop_box(image,registration,faces):
    """Keep the source aspect ratio and make room for visible head and hair."""
    from math import gcd
    W,H=image.size
    gw,gh=registration["grid_size"]; x,y,w,h=registration["grid_xywh"]
    unit=gcd(W,H)
    units=max(1,round(unit*(w/gw+h/gh)/2))
    cw,ch=(W//unit)*units,(H//unit)*units
    l,t=round(x*W/gw),round(y*H/gh)
    protected=[]
    for a,b,c,d in faces:
        if l<=.5*(a+c)<=l+cw and t<=.5*(b+d)<=t+ch:
            # Detectors return skin/face bounds; the head, hair and turning profile
            # extend beyond them. Leave horizontal room on either side of each face.
            protected.append((max(0,a-.88*(c-a)),max(0,b-.45*(d-b)),
                              min(W,c+.88*(c-a)),min(H,d+.23*(d-b))))
    if protected:
        xmin,ymin=min(b[0] for b in protected),min(b[1] for b in protected)
        xmax,ymax=max(b[2] for b in protected),max(b[3] for b in protected)
        if xmax-xmin>cw or ymax-ymin>ch:
            return None    # two subjects cannot both be safely framed in the requested crop
        l=min(l,int(xmin)); t=min(t,int(ymin))
        l=max(l,int(np.ceil(xmax-cw))); t=max(t,int(np.ceil(ymax-ch)))
    l=max(0,min(W-cw,l));t=max(0,min(H-ch,t))
    return [l,t,l+cw,t+ch]


def _state_continues(previous, current):
    """A held environmental change may outlive an outdated generated opening."""
    if not _continuous(previous,current) or not previous.get("setting") or not current.get("setting"):
        return False
    before,after=storyboard_frames.framing(previous),storyboard_frames.framing(current)
    if before is None or after is None or after<=before:
        return False
    if "character" not in previous.get("reference_roles",[]) or "character" not in current.get("reference_roles",[]):
        return False
    if not previous.get("end_state") or previous["end_state"].strip()!=str(current.get("previous_end_state","")).strip():
        return False
    last=previous.get("confirmed_shot","")
    next_action=current.get("confirmed_shot","")
    # Read the approved shot, never the model's suggested new background.
    if re.search(r"切(?:到|向|去|换)|换(?:机位|镜头|角度|场景)|另一(?:位|个|人|处)|重新入|返回原|回到原|"
                 r"cut to|another (?:person|subject|location)|new angle", next_action,re.I):
        return False
    environment=re.search(r"(?:天光|光线|日光|阳光|灯光|夜色|照明|天空|风雪|暴雨|火光|烟雾|窗帘|门窗).{0,16}"
                          r"(?:透|洒|照|亮|暗|熄|开|关|拉|落|入|起|退|散|变)|(?:驶出|穿出|开出|走出).{0,8}(?:隧道|暗处|阴影)|"
                          r"(?:lights?|sunlight|daylight|mist|smoke|storm|curtains?).{0,20}"
                          r"(?:fills?|enters?|brightens?|darkens?|opens?|closes?|clears?|fades?|breaks?)",
                          last,re.I)
    continuation=re.search(r"停留|仍[然旧在]|依然|依旧|保持|继续|凝望|注视|remains?|continues?|keeps? (?:her|his|their)|"
                           r"lingers?|still (?:looking|watching|facing)",next_action,re.I)
    return bool(environment and continuation)


def _garment_track(opening,frame,appearance):
    """Reframe a turned-away character using the approved garment color on both real frames."""
    from .prop_match import COLOR_NAMES, _colors
    colors=[color for zh,color in COLOR_NAMES.items()
            if re.search(rf"{zh}[^，。,.]{{0,10}}(?:衣|衫|夹克|服|外套|裙)|\b{color}\b[^,.]{{0,24}}\b"
                         r"(?:jacket|shirt|blouse|coat|dress|uniform|sweater)\b",appearance,re.I)]
    if len(colors)!=1:return []
    W,H=frame.size
    def component(im):
        a=np.asarray(im.convert("RGB").resize((120,160),Image.Resampling.BOX))
        _,soft=_colors(a,colors[0])
        labels,count=ndimage.label(soft)
        if not count:return None
        hits=np.bincount(labels.ravel());hits[0]=0
        mask=labels==hits.argmax()
        yy,xx=np.where(mask)
        if not .015<len(xx)/mask.size<.35 or np.ptp(xx)<8 or np.ptp(yy)<12:
            return None
        return mask,yy,xx
    with Image.open(opening) as im:before=component(im)
    after=component(frame)
    if before is None or after is None:return []
    intersection_over_union=float((before[0]&after[0]).sum()/(before[0]|after[0]).sum())
    if intersection_over_union<.42:return []
    _,yy,xx=after
    top=yy.min();width=(np.ptp(xx)+1)*W/120
    shoulders=xx[yy<top+.22*(np.ptp(yy)+1)]
    if len(shoulders)<5:return []
    cx=float(np.median(shoulders)*W/120);top=float(top*H/160)
    box=[max(0,cx-.38*width),max(0,top-.82*width),min(W,cx+.38*width),min(H,top+.05*width)]
    return [{"box":[round(n,2) for n in box],"kind":"headroom_above_matched_garment",
             "color":colors[0],"garment_mask_iou":round(intersection_over_union,4)}]


def _continuing_crop(image, previous, current, faces):
    """Choose a conservative cut-in about the real visible subject, retaining look room."""
    W,H=image.size
    if not faces:
        return [0,0,W,H]
    old,new=storyboard_frames.framing(previous),storyboard_frames.framing(current)
    ratio=max(.62,min(.84,old/new))
    # Keep each visible face and the surrounding hair/turning profile in the crop.
    left=min(max(0,f[0]-.85*(f[2]-f[0])) for f in faces)
    top=min(max(0,f[1]-.45*(f[3]-f[1])) for f in faces)
    right=max(min(W,f[2]+.85*(f[2]-f[0])) for f in faces)
    bottom=max(min(H,f[3]+.55*(f[3]-f[1])) for f in faces)
    from math import gcd,ceil
    units=gcd(W,H)
    scale=min(units,max(1,ceil(units*max(ratio,(right-left)/W,(bottom-top)/H))))
    cw,ch=scale*(W//units),scale*(H//units)
    cx=.5*(min(f[0] for f in faces)+max(f[2] for f in faces))
    cy=.5*(min(f[1] for f in faces)+max(f[3] for f in faces))
    x=round(cx-cw*min(.62,max(.38,cx/W)))
    y=round(cy-.40*ch)
    x=max(0,min(W-cw,min(int(left),max(x,ceil(right-cw)))))
    y=max(0,min(H-ch,min(int(top),max(y,ceil(bottom-ch)))))
    return [x,y,x+cw,y+ch]


def extract(plan,index,video,opening,next_opening,dest):
    previous,current=plan["shots"][index-2:index]
    matched=same_camera(previous,current,opening,next_opening)
    registration=None if matched else _register_tighter(previous,current,opening,next_opening)
    carry_state=not matched and registration is None and _state_continues(previous,current)
    if not matched and not registration and not carry_state:return None
    source_hash=digest(video)
    single=dict(plan,shots=[previous])
    dest.mkdir(parents=True,exist_ok=True)
    track=editing._tracks(single,[video],[source_hash],dest,"无声")[0]
    pos=int(track["out_frame_exclusive"])-1
    result=dest/"cut-frame.png";record=dest/"receipt.json"
    planned_hash=digest(next_opening);opening_hash=digest(opening)
    if record.exists():
        old=json.loads(record.read_bytes())
        if (old.get("source_sha256")!=source_hash or old.get("frame_index")!=pos
                or old.get("planned_opening_sha256")!=planned_hash
                or old.get("previous_opening_sha256",opening_hash)!=opening_hash
                or not result.is_file() or digest(result)!=old.get("sha256")):
            raise ValueError("衔接帧与上一个镜头的选段或下一镜的分镜记录不一致。")
        return result
    tmp=dest/"cut-frame.partial.png"
    subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-i",str(video),"-map","0:v:0","-vf",
                    f"select=eq(n\\,{pos})","-frames:v","1",str(tmp)],check=True,capture_output=True,timeout=90)
    details={}
    if registration or carry_state:
        # Only carry a *changed* visual state across a cut-in. A separately
        # prepared initial/reaction pose remains authoritative in a static setup.
        with Image.open(tmp) as im: frame=im.convert("RGB")
        with Image.open(opening) as im: old=np.asarray(im.convert("RGB").resize((120,160),Image.Resampling.BOX),float)
        new=np.asarray(frame.resize((120,160),Image.Resampling.BOX),float)
        changed=float(np.mean(np.abs(new-old).mean(axis=2)>22))
        anchor_a,anchor_b=(_structure(p,(120,160),True) for p in (opening,tmp))
        structure=_correlation(anchor_a,anchor_b)
        if changed<.12 or (registration and structure<.38):
            tmp.unlink()
            return None
        faces=_faces_in_frame(frame) if "character" in current.get("reference_roles",[]) else []
        tracked=[]
        if carry_state:
            if not faces:
                appearance=str((plan.get("references") or {}).get("character",""))
                tracked=_garment_track(opening,frame,appearance)
            crop=_continuing_crop(frame,previous,current,faces or [x["box"] for x in tracked])
        else:
            crop=_crop_box(frame,registration,faces)
        if crop is None:
            tmp.unlink()
            return None
        sample=digest(tmp)
        cropped=frame.crop(crop)
        cropped.save(tmp,format="PNG")
        details=dict(transform="continuous_state_cut_in" if carry_state else "registered_cut_in",
                     source_frame_size=list(frame.size),
                     decoded_frame_rgb_sha256=hashlib.sha256(frame.tobytes()).hexdigest(),
                     full_frame_png_sha256=sample,crop_xyxy=crop,
                     framing_registration=registration,scene_changed_fraction=round(changed,4),
                     scene_structure_correlation=round(structure,4),
                     detected_face_boxes_xyxy=[[round(i,2) for i in f] for f in faces])
        if carry_state:
            details.update(confirmed_continuation=current["confirmed_shot"],previous_end_state=previous["end_state"],
                           tracked_heads=tracked)
            if not faces and re.search(r"微笑|笑容|神情|表情|眼神|眼眶|垂泪|smil|expression|tear|eyes",current["confirmed_shot"],re.I):
                locked=re.search(r"固定机位|固定镜头|锁定机位|locked.off|fixed camera",current["confirmed_shot"],re.I)
                details["camera_continuation"]=(
                    "Keep this camera fixed. The subject turns just enough for the face to come into profile, while the eyes stay directed toward the same point offscreen."
                    if locked else "Beginning from the actual pose shown, the camera eases laterally on the same side of the subject to reveal their natural profile. Keep their eyes directed at the same point offscreen.") + (
                    " Maintain screen direction and the light and surroundings visible at the end of the previous shot. Let the requested facial expression read in profile.")
    tmp.replace(result)
    source_job=video.parent/"video-job.json"
    write_json(record,dict(state="completed",model="H3-cut-frame",image=result.name,
               sha256=digest(result),source_sha256=source_hash,source_file=os.path.relpath(video,dest),
               source_prompt_id=json.loads(source_job.read_bytes())["prompt_id"] if source_job.is_file() else None,
               frame_index=pos,fps=track["fps"],in_frame=track["in_frame"],
               out_frame_exclusive=track["out_frame_exclusive"],planned_opening_sha256=planned_hash,
               previous_opening_sha256=opening_hash,**details))
    return result
