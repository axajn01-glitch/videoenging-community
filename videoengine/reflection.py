"""Inspect a requested face and glass reflection using only local image pixels."""
import itertools
import json
from pathlib import Path

import numpy as np
from PIL import Image

from . import face_pose
from .recovery import write_json


def _faces(rgb):
    views = face_pose._faces([rgb, np.ascontiguousarray(rgb[:, ::-1])])
    def observations(array, faces, flip):
        h,w=array.shape[:2]
        obs=[]
        for face in faces:
            l,t,r,b=np.rint(face["bbox_xyxy"]).astype(int)
            l,t=max(0,l),max(0,t);r,b=min(w,r),min(h,b)
            if r-l<12 or b-t<15:
                continue
            xy=face["landmarks_xy"]
            eyes=xy[263]-xy[33]
            yaw=float((xy[4]-.5*(xy[33]+xy[263]))@eyes/max(1,eyes@eyes))
            roi=array[t:b,l:r].astype(float)
            gray=roi.mean(2)
            # Compare only scene colours and luminance. These are not identity descriptors.
            patches=[]
            for x,y in np.rint(xy[[123,352,205,425,118,347,50,280,4,1]]).astype(int):
                if 2<=x<w-2 and 2<=y<h-2:
                    patches.append(np.median(array[y-2:y+3,x-2:x+3],axis=(0,1)))
            if not patches:continue
            colour=np.median(patches,axis=0)
            chroma=255*colour/max(1,colour.sum())
            box=[w-r,t,w-l,b] if flip else [l,t,r,b]
            obs.append(dict(box=list(map(int,box)),yaw=-yaw if flip else yaw,
                            light=float(gray.mean()),contrast=float(np.percentile(gray,80)-np.percentile(gray,20)),
                            chroma=chroma,score=float(face["score"])))
        return obs
    a=observations(rgb,views[0],False)
    b=observations(rgb[:,::-1],views[1],True)
    pairs=[]
    for i,v in enumerate(a):
        for j,u in enumerate(b):
            l,t,r,bot=v["box"];L,T,R,B=u["box"]
            area=(r-l)*(bot-t); other=(R-L)*(B-T)
            overlap=max(0,min(r,R)-max(l,L))*max(0,min(bot,B)-max(t,T))
            iou=overlap/max(1,area+other-overlap)
            if iou>=.22:pairs.append((iou,i,j))
    used_a,used_b=set(),set()
    stable=[]
    for iou,i,j in sorted(pairs, reverse=True):
        if i in used_a or j in used_b:continue
        used_a.add(i);used_b.add(j)
        v,u=a[i],b[j]
        # Repeat the observation with the image flipped. The bright tunnel mouth
        # in the previous release acquired facial landmarks in only one view.
        stable.append(dict(box=np.mean([v["box"],u["box"]],axis=0).round().astype(int).tolist(),
                           yaw=[v["yaw"],u["yaw"]],chroma=.5*(v["chroma"]+u["chroma"]),
                           light=.5*(v["light"]+u["light"]),contrast=.5*(v["contrast"]+u["contrast"])))
    return stable,[len(a),len(b)]


def _glass_line(rgb,box):
    """Look for a straight pane edge or background streak continuing across the image in the glass."""
    gray=rgb.mean(axis=2)
    h,w=gray.shape
    l,t,r,b=box;fw=r-l;fh=b-t;cx=(r+l)/2
    x=np.arange(max(1,round(cx-1.18*fw)),min(w-1,round(cx+1.18*fw)),2)
    if len(x)<14:return 0.
    bands=np.array_split(np.arange(len(x)),3)
    best=0.
    step=max(1,round(min(h,w)/200))
    for slope in np.linspace(-.65,.65,17):
        for cy in range(int(b-.15*fh),min(h-step-1,int(b+1.75*fh)),step):
            y=np.rint(cy+slope*(x-cx)).astype(int)
            if y.min()<=step or y.max()>=h-step-1:continue
            delta=gray[y+step,x]-gray[y-step,x]
            support=max(min(np.mean(sign*delta[part]>14) for part in bands) for sign in (-1,1))
            best=max(best,float(support))
    return best


def _divider(rgb, left, right):
    """A nearly upright glass/frame boundary between the reflected and solid faces."""
    gray=rgb.mean(axis=2)
    h,w=gray.shape
    a,t,b,u=left; c,T,d,U=right
    x_min, x_max = (a+3*b)/4,(3*c+d)/4
    height=max(u-t,U-T)
    top=max(2,round(min(t,T)-.55*height))
    bot=min(h-2,round(max(u,U)+.55*height))
    if bot-top<25 or x_max-x_min<5:return 0.
    y=np.arange(top,bot,2); bands=np.array_split(np.arange(len(y)),3)
    step=max(1,round(min(h,w)/200));best=0.
    for slope in np.linspace(-.25,.25,13):
        for mid in range(round(x_min),round(x_max),step):
            x=np.rint(mid+slope*(y-y.mean())).astype(int)
            if x.min()<=step or x.max()>=w-step-1:continue
            delta=gray[y,x+step]-gray[y,x-step]
            best=max(best,max(min(np.mean(sign*delta[s]>18) for s in bands) for sign in (-1,1)))
    return float(best)


def observe(image):
    """An optical consistency check. Two detections alone are insufficient."""
    with Image.open(image) as f:
        im=f.convert("RGB")
    im.thumbnail((550,740),Image.Resampling.LANCZOS)
    rgb=np.asarray(im)
    faces,counts=_faces(rgb)
    rec={"state":"unresolved","views_face_counts":counts,"stable_regions":len(faces),
         "image_size":list(im.size),"pairs":[]}
    for a,b in itertools.combinations(faces,2):
        a,b=sorted([a,b],key=lambda f: f["box"][0])
        ax,ay,ar,ab=a["box"];bx,by,br,bb=b["box"]
        fw=max(ar-ax,br-bx);fh=max(ab-ay,bb-by)
        sep=(bx+br-ax-ar)/2
        if sep<.8*fw or abs((by+bb-ay-ab)/2)>.75*fh or min(ab-ay,bb-by)<.42*fh:
            continue
        facing=max(a["yaw"])>.10 and min(b["yaw"])<-.10
        reflected,solid=sorted((a,b),key=lambda f:f["contrast"])
        contrast=reflected["contrast"]/max(1.,solid["contrast"])
        light=reflected["light"]/max(1.,solid["light"])
        chroma=float(np.abs(reflected["chroma"]-solid["chroma"]).mean())
        line=_glass_line(rgb,reflected["box"])
        divider=_divider(rgb,a["box"],b["box"])
        obs={"subject_box":solid["box"],"reflection_box":reflected["box"],
             "tone_ratio":round(light,3),"contrast_ratio":round(contrast,3),
             "colour_difference":round(chroma,2),"opposing_gaze":bool(facing),
             "glass_line_support":round(line,3),"divider_support":round(divider,3)}
        rec["pairs"].append(obs)
        # A strongly translucent silhouette can lose its profile landmarks in
        # transmitted scenery. Accept that case only with much stronger planar
        # and photometric evidence, and no strongly contradictory orientation.
        layered=(line>=.78 and contrast<=.67 and light<=.82 and chroma<=9 and
                 max(a["yaw"])>-.25 and min(b["yaw"])<.25)
        if (facing or layered) and contrast<=.85 and light<=.94 and chroma<=15 and max(line,divider)>=.48:
            rec["state"]="optically_consistent"
            break
    return rec


def review(image, requirement):
    if requirement["surface"]=="mirror":
        # A silvered mirror can be equally bright and opaque. The glass-window
        # translucency measurement is inapplicable; retain the explicit prompt.
        return {"state":"prompt_only","surface":"mirror"}
    return {"surface":"window",**observe(image)}


def edit(source, prompt, folder, progress, requirement):
    from . import first_frame_editor,media

    folder=Path(folder)
    ledger=folder/"reflection-checks.json"
    checks=json.loads(ledger.read_bytes()) if ledger.is_file() else []
    for item in checks:
        if item["accepted"]:
            out=(folder/item["file"]).resolve()
            out.relative_to(folder.resolve())
            if media._sha(out)!=item["sha256"] or media._sha(source)!=item["source_sha256"]:
                raise ValueError("倒影构图的源图或候选文件发生变化。")
            return out
    for _ in range(2):
        attempt=len(checks)+1
        dest=folder if attempt==1 else folder/f"glass-attempt-{attempt:02}"
        text=prompt
        if checks:
            text += "让真实人物留在玻璃外，窗框内是同一张脸角度相对的较淡反射；车外的纹理可透过映像。两侧都要入画。"
        image=first_frame_editor.edit(source,text,dest,progress)
        check=review(image,requirement)
        accepted=check["state"] in {"optically_consistent","prompt_only"}
        checks.append({"attempt":attempt,"file":str(image.relative_to(folder)),"sha256":media._sha(image),
                       "source_sha256":media._sha(source),"observation":check,"accepted":accepted})
        write_json(ledger,checks)
        if accepted:return image
        progress("开场编辑未能核对窗内倒影，正在按同一参考图复核构图。")
    raise RuntimeError("这次开场编辑的窗中倒影仍未能核对。两张候选均已保留，可重新制作或手动确认首帧。")
