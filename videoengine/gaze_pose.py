"""Read directional head pose from the bundled CPU mesh to check a specified reaction."""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import face_pose
from .recovery import digest, write_json


def _torn_contour(rgb, xy):
    """Count repeated sharp sawtooth resets on a single eye-to-mouth cheek edge."""
    center=xy[[33,263]].mean(axis=0)
    span=abs(xy[454,0]-xy[234,0])
    if span < 36 or xy[13,1]-center[1] < .20*span:
        return None
    l,t=round(center[0]-.85*span),round(center[1]-.28*span)
    r,b=round(center[0]+.85*span),round(xy[13,1]+.10*span)
    if min(l,t)<0 or r>rgb.shape[1] or b>rgb.shape[0]:return None
    image=Image.fromarray(rgb).crop((l,t,r,b)).resize((170,round((b-t)*100/span)),Image.Resampling.BOX)
    gray=np.asarray(image).mean(axis=2)
    nose=(xy[4,0]-l)*100/span; y0=round((center[1]-t)*100/span)+3
    y1=min(len(gray)-1,round((xy[13,1]-t)*100/span)-2)
    if y1<=y0+12:return None
    for left in (True,False):
        g=gray if left else gray[:,::-1]
        limit=round(nose-2) if left else round(169-nose-2)
        start=max(1,limit-46)
        if limit<=start+12 or limit>=g.shape[1]:continue
        edge=[]
        for row in g[y0:y1]:
            threshold=np.clip(np.percentile(row[65:110],78)*.53,33,105)
            dark=np.flatnonzero(row[start:limit]<threshold)
            edge.append(start+int(dark[-1]) if len(dark) else start-1)
        points=[]
        for y in range(5,len(edge)-3):
            peak=max(edge[y-1:y+1])
            drop=peak-min(edge[y+1:y+4]); rise=peak-min(edge[y-5:y-1])
            if drop>=8 and rise>=5 and (not points or y-points[-1][0]>5):
                points.append([y,int(drop),int(rise)])
        # A single jump is common at a normal nostril, glasses, lip or strand.
        # Repeated diagonal ramps separated by discontinuous resets are distinctive.
        if len(points)>=2:
            smooth=0
            for y,_,_ in points:
                ramps=[edge[max(0,y-end-6):y-end] for end in (0,-1)]
                for z in ramps:
                    delta=np.diff(z)
                    if (len(delta)==5 and np.count_nonzero((delta>=1)&(delta<=5))>=3
                            and delta.min()>=-2 and delta.max()<=6 and z[-1]-z[0]>=4):
                        smooth+=1
                        break
            if smooth>=2:
                return {"side":"left" if left else "right","reset_rows":points,"diagonal_ramps":smooth}
    return None


def inspect(rgb, faces, expected):
    result = {"expected": expected, "faces":len(faces), "state":"unmeasured"}
    if len(faces)!=1:
        return result
    face=faces[0]
    xy=np.asarray(face["landmarks_xy"],dtype=float)
    if xy.shape!=(478,2) or not np.isfinite(xy).all():
        return result
    eyes=xy[[33,263]]
    width=float(np.linalg.norm(eyes[1]-eyes[0]))
    cheek_span=float(np.linalg.norm(xy[454]-xy[234]))
    if float(face["score"]) < .67 or width<16 or cheek_span<20:
        return result
    axis=(eyes[1]-eyes[0])/width
    # The projected nose relative to the eye and cheek midpoints gives two
    # signed measurements; they must agree before rejecting a real sample.
    if axis[0] < .78:
        return result
    nose=xy[4]
    eye_offset=float(((nose-eyes.mean(0))@axis)/width)
    cheek_offset=float(((nose-(xy[234]+xy[454])*.5)@axis)/cheek_span)
    box=xy[[10,152,234,454]]
    result.update(score=round(float(face["score"]),4), eye_span_px=round(width,2),
                  nose_from_eyes=round(eye_offset,4), nose_from_cheeks=round(cheek_offset,4),
                  head_box_xyxy=[round(float(box[:,0].min())),round(float(box[:,1].min())),
                                 round(float(box[:,0].max())),round(float(box[:,1].max()))])
    sign = -1 if expected["side"] == "left" else 1
    eye,cheek = sign*eye_offset,sign*cheek_offset
    shapes=face.get("blendshapes",{})
    down=[shapes[k] for k in ("eyeLookDownLeft","eyeLookDownRight") if k in shapes]
    blink=[shapes[k] for k in ("eyeBlinkLeft","eyeBlinkRight") if k in shapes]
    looking_down=len(down)==len(blink)==2 and min(down)>.48 and min(blink)>.28
    if len(down)==len(blink)==2:
        result.update(eye_look_down=[round(float(v),3) for v in down],
                      eye_blink=[round(float(v),3) for v in blink])
    tear=_torn_contour(rgb,xy)
    if tear:
        result.update(state="torn_contour",contour=tear)
        return result
    if expected["stage"]=="after_turn":
        if eye>=.18 and cheek>=.24 and not looking_down:
            result["state"]="matched"
        elif eye<=.11 and cheek<=.15:
            result["state"]="opposite_or_frontal"
        elif looking_down:
            result["state"]="still_looking_down"
    else:
        if eye>=.24 and cheek>=.30:
            result["state"]="already_turned"
        elif eye<=.14 and cheek<=.18:
            result["state"]="matched"
    return result


def measure(path, expected):
    rgb=face_pose._rgb(path)
    return inspect(rgb,face_pose._faces([rgb])[0],expected)


def layout(frame, expected):
    """Let native diffusion resample the head inside an untouched optical crop."""
    rgb=face_pose._rgb(frame)
    faces=face_pose._faces([rgb])[0]
    if len(faces)!=1 or float(faces[0]["score"])<.60:
        return None
    xy=np.asarray(faces[0]["landmarks_xy"],dtype=float)
    if xy.shape!=(478,2) or not np.isfinite(xy).all():
        return None
    lo=xy.min(axis=0); hi=xy.max(axis=0); span=hi-lo
    if min(span)<24:return None
    x0,y0=np.maximum(0,np.floor(lo-span*[.45,.45]).astype(int))
    x1,y1=np.minimum([frame.width-1,frame.height-1],np.ceil(hi+span*[.45,.15]).astype(int))
    mask=Image.new("L",frame.size)
    ImageDraw.Draw(mask).ellipse((int(x0),int(y0),int(x1),int(y1)),fill=246)
    mask=mask.filter(ImageFilter.GaussianBlur(max(2,round(min(span)*.09))))
    return frame,mask,dict(method="native_head_inpaint",expected=expected,
                           head_crop_xyxy=[int(x0),int(y0),int(x1),int(y1)],
                           transformed_face_pixels=False)


def edit(reference, prompt, folder, progress, expected):
    from . import first_frame_editor, storyboard_frames
    ledger=folder/'gaze-checks.json'
    rows=json.loads(ledger.read_bytes()) if ledger.is_file() else []
    before=digest(reference)
    if rows:
        if rows[0]["source_sha256"]!=before or rows[0]["requested"]!=prompt or rows[0]["review"]["expected"]!=expected:
            raise ValueError("该头姿候选已绑定其他参考或指令。")
        if rows[-1]["accepted"]:
            p=(folder/rows[-1]["file"]).resolve()
            p.relative_to(folder.resolve())
            if digest(p)!=rows[-1]["sha256"]:
                raise ValueError("已采用的头姿候选图发生变化。")
            return p
    from . import pose_reference
    if not rows and expected["stage"]=="before_cue":
        # When the paired turn came from a real video, its own pre-turn frames
        # preserve hands, lighting and identity better than reversing the edit.
        linked=pose_reference.before_from_turn(reference,folder/"before-turn",expected)
        if linked:
            result=measure(linked,expected)
            rec=json.loads((linked.parent/"receipt.json").read_bytes())
            rows.append(dict(attempt=1,requested=prompt,file=str(linked.relative_to(folder)),
                             sha256=digest(linked),source_sha256=before,seed=rec["seed"],
                             job_id=rec["prompt_id"],review=result,accepted=True))
            write_json(ledger,rows)
            return linked
    for _ in range(2):
        attempt=len(rows)+1
        use_video = expected["stage"]=="after_turn" if not rows else rows[-1].get("route")!="native_turn"
        if use_video:
            # Always go back to the clean adopted source. Never condition a
            # second face on a rejected edit of that face.
            dest=folder/f"natural-turn-{attempt:02}"
            try:
                path=pose_reference.natural_turn(reference,prompt,dest,progress,expected)
            except pose_reference.NoMatchingPose:
                record=json.loads((dest/'receipt.json').read_bytes())
                rows.append(dict(attempt=attempt,requested=prompt,source_sha256=before,seed=record["seed"],
                                 job_id=record["prompt_id"],route="native_turn",
                                 review={"expected":expected,"state":"no_measured_frame"},accepted=False))
                write_json(ledger,rows)
                continue
            record=json.loads((dest/'receipt.json').read_bytes())
            job_id=record["prompt_id"]
        else:
            dest=folder if not rows else folder/f"native-inpaint-{attempt:02}"
            path=first_frame_editor.edit(reference,prompt,dest,progress,head_pose=expected)
            record=json.loads((dest/'receipt.json').read_bytes())
            job_id=record["attempts"][-1].get("job_id")
        result=measure(path,expected)
        h=digest(path)
        if record["output_sha256"]!=h or record["source_sha256"]!=before:
            raise ValueError("头姿图像与绑定的原始参考或生成记录不一致。")
        accepted=result["state"]=="matched" if use_video else result["state"] not in (
            "opposite_or_frontal","already_turned","still_looking_down","torn_contour")
        rows.append(dict(attempt=attempt,requested=prompt,file=str(path.relative_to(folder)),sha256=h,
                         source_sha256=before,seed=record["seed"],job_id=job_id,review=result,accepted=accepted,
                         route="native_turn" if use_video else "native_inpaint"))
        write_json(ledger,rows)
        if accepted:
            return path
    raise RuntimeError("头姿候选未通过方向或轮廓核对，图像、视频与工单已保留。可以继续制作以重试。")
