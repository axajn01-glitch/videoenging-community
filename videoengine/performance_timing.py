"""Bind a requested opening pause and the following expression to the native H3 timeline."""
import re
import hashlib
import json

from PIL import Image

_NUM = {"半": 0.5, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
        "七": 7, "八": 8, "九": 9, "十": 10}
_PAUSE = re.compile(r"(?:停(?:留|顿|住)?|等待|等|保持(?:原姿势|姿势不动|不动|静止))\s*"
                    r"(?P<seconds>\d+(?:\.\d+)?|[半一二两三四五六七八九十])\s*秒(?:钟)?"
                    r"[，,、。\s]*(?:后|以后|之后)?[，,、。\s]*(?:然后|随后|才|再)\s*(?P<action>[^。；;！？!?\n]+)")
_OPENING_CHANGE = re.compile(r"拿起|拿到|伸手|伸向|碰到|触碰|抓住|握住|放下|放回|站起|起身|走[到出入过向进]|"
                             r"抬[起手头眼]|转[身头向过]|回头|闭上|睁开|低下|举起|推开|拉开|跑|跳|笑了")
_VISIBLE_RESPONSE = re.compile(r"笑|皱眉|闭[上眼]|睁[开眼]|抿[住嘴唇]|点头|摇头|抬眼|垂眼|转头")
_SHORT_PAUSE = re.compile(r"(?:停顿|停留|停住|停)(?:一下|片刻|一会儿)?\s*[，,、。\s]*(?:然后|随后|才|再)\s*(?P<action>[^。；;！？!?\n]+)")

def timing(shot):
    # The opening-image anchor is valid only when the pause precedes a new action.
    # A pause halfway through reaching for something belongs to the hand retake path.
    text = str(shot.get("retake_instruction") or shot.get("confirmed_shot") or "")
    m = _PAUSE.search(text)
    implied = m is None
    if implied:
        m = _SHORT_PAUSE.search(text)
        if not m or "笑" not in m["action"] or not _closed_request({"action":m["action"]}):
            return None
    if not m or _OPENING_CHANGE.search(text[:m.start()]):
        return None
    action = re.split(r"[，,。]?\s*(?:其他|其余)镜头", m["action"], maxsplit=1)[0].strip(" ，,")
    if not _VISIBLE_RESPONSE.search(action):
        return None
    sec = 1.0 if implied else (_NUM[m["seconds"]] if m["seconds"] in _NUM else float(m["seconds"]))
    duration = float(shot.get("duration_seconds") or 5)
    if not (0 < sec < duration):
        return None
    result = {"seconds": sec, "action": action, "request": m[0], "duration_seconds": duration}
    if implied:
        result["duration_source"] = "one_second_for_unspecified_brief_pause"
    return result

def _closed_request(cue):
    return bool(re.search(r"不露[出]?[齿牙]|闭[着上]?嘴|抿嘴|闭唇|双唇[闭合紧]", cue["action"]))


def expression_inputs(frame, cue, dest, progress, prior_take=None, *, submitted=False):
    """Prepare and bind an explicit neutral hold and subsequent closed smile on the same face."""
    from . import face_pose
    from .recovery import digest, write_json
    if not (_closed_request(cue) and "笑" in cue["action"]):
        return frame, response_image(frame,cue,dest,progress,prior_take), None
    audit = dest/"response-pose-review.json"
    opening, endpoint = dest/"performance-opening.png", dest/"response-pose.png"
    request = dict(opening_sha256=digest(frame),cue=cue,
                   prior_take_sha256=digest(prior_take) if prior_take is not None else None)
    if audit.is_file():
        old = json.loads(audit.read_bytes())
        if (old.get("mode") in ({"neutral_hold_and_closed_smile_v2","neutral_hold_and_closed_smile_v1"} if submitted
                                else {"neutral_hold_and_closed_smile_v2"}) and old.get("request")==request
            and opening.is_file() and endpoint.is_file()
            and digest(opening)==old.get("opening_sha256") and digest(endpoint)==old.get("endpoint_sha256")):
            return opening,endpoint,old
    pair = face_pose.timed_smile_pair(frame,prior_take,dest)
    if pair is None:
        write_json(audit,dict(request=request,mode="visible_expression_not_resolved"))
        raise ValueError("镜头中未能核实同一人物的中性闭唇开场和轻微笑容。可选择同镜中能看清嘴部的首帧继续重拍。")
    opening,endpoint,record = pair
    record.update(mode="neutral_hold_and_closed_smile_v2",request=request,
                  input_file=frame.name,opening_file=opening.name,endpoint_file=endpoint.name)
    write_json(audit,record)
    return opening,endpoint,record


def response_image(frame, timing, dest, progress, prior_take=None):
    # A newly edited endpoint supplies the requested expression. Never substitute a
    # saved donor's different expression, and never replace the approved first frame.
    from . import first_frame_editor
    from .recovery import write_json
    out = dest/"response-pose.png"
    audit = dest/"response-pose-review.json"
    def sha(p):
        with p.open("rb") as stream:
            return hashlib.file_digest(stream,"sha256").hexdigest()
    request = {"opening_sha256":sha(frame),"cue":timing,
               "prior_take_sha256":sha(prior_take) if prior_take is not None else None}
    if audit.exists():
        old = json.loads(audit.read_bytes())
        if old.get("request")==request:
            if old.get("endpoint_sha256") and out.is_file() and sha(out)==old["endpoint_sha256"]:
                return out
            if old.get("mode")=="opening_anchor_only":
                return None
    record={"request":request}
    closed=_closed_request(timing)
    if closed and re.search(r"笑",timing["action"]):
        from . import face_pose
        # Derive only a still guide from the real, bound face. The delivered pixels
        # will come from a new H3 inference, never from a warped/repeated video frame.
        guide=face_pose.closed_smile_guide(frame,out)
        if guide:
            record.update(mode="measured_closed_smile_guide",guide=guide,endpoint_sha256=sha(out))
            write_json(audit,record)
            return out
        if prior_take is not None:
            donor=dest/"prior-closed-expression.png"
            selection=face_pose.choose_closed_reference(prior_take,donor)
            if selection:
                import numpy as np
                with Image.open(frame) as a, Image.open(donor) as b:
                    a=np.asarray(a.convert("RGB").resize((90,120)),dtype=float)
                    b=np.asarray(b.convert("RGB").resize((90,120)),dtype=float)
                    rim=np.ones((120,90),dtype=bool);rim[15:-15,14:-14]=False
                    delta=float(np.abs(a[rim]-b[rim]).mean())
                record["prior_selection"]={"source":selection,"border_mae":round(delta,3)}
                if delta <= 20:
                    guide=face_pose.closed_smile_guide(donor,out)
                    if guide:
                        record.update(mode="same_take_closed_smile_guide",guide=guide,endpoint_sha256=sha(out))
                        write_json(audit,record)
                        return out
    instruction = ("只编辑这张首帧中人物的眼神、表情或头部姿态，画出这个动作刚成立时的一瞬。"
                   "人物身份、衣服、背景、光线、镜头位置和左右方向保持原图。"
                   "本次唯一动作要求：" + timing["action"])
    if closed:
        instruction += " 保持上下唇轻轻相贴，只让嘴角轻微上扬。保留柔和的眼神与相同的下颌位置。"
    result = first_frame_editor.edit(frame, instruction, dest/"timed-response", progress)
    if closed:
        from . import face_pose
        measured=face_pose.measure(result)
        record["image_editor_result"]=measured
        if measured.get("state")!="closed":
            # An uncertain profile or a visibly open mouth must not be a forced last frame.
            record.update(mode="opening_anchor_only",endpoint_sha256=None)
            write_json(audit,record)
            progress("表情参考没有通过闭唇核对，保留停顿的时间约束，由本地视频模型生成后续表演。")
            return None
    with Image.open(frame) as ref, Image.open(result) as pose:
        scale = ref.size
        prepared = pose.convert("RGB")
        if prepared.size != scale:
            prepared = prepared.resize(scale, Image.Resampling.LANCZOS)
        staged = out.with_name("response-pose.writing.png")
        prepared.save(staged)
        staged.replace(out)
    record.update(mode="edited_endpoint",endpoint_sha256=sha(out))
    write_json(audit,record)
    return out

def apply(flow, cue, endpoint, fps=24):
    """Place real images at the end of the pause and shortly after it. No duplicated output frames."""
    length = int(flow["8"]["inputs"]["length"])
    hold = round(cue["seconds"] * fps)
    last = min(length-1, round(cue["duration_seconds"]*fps)-1)
    if not (0 < hold < last):
        return None
    # Emphasise onset, not a snap-cut. A subtle expression develops after the cue.
    settled = min(last, hold + max(4, round(.60*fps)))
    positive = flow["9"]["inputs"]["conditioning"]
    schedule = [("86","17",hold)]
    if endpoint is not None:
        flow["85"] = {"class_type":"LoadImage", "inputs":{"image":endpoint["load_image"]}}
        schedule.append(("87","85",settled))
        flow["8"]["inputs"]["last_frame"] = ["85",0]
    for node, img, t in schedule:
        flow[node] = {"class_type":"MiniMaxH3AddGuide","inputs":{
            "positive":positive,"vae":["4",0],"latent":["8",1],"image":[img,0],"frame_idx":t}}
        positive = [node,0]
    flow["9"]["inputs"]["conditioning"] = positive
    prompt = f"Hold the opening position for the first {cue['seconds']:g} seconds, with natural breathing. At {cue['seconds']:g} seconds begin the change immediately. "
    if endpoint is not None:
        prompt += "Reach the supplied response pose. "
    if _closed_request(cue):
        prompt += ("Start with a calm, neutral face. The mouth corners rest until the cue. "
                   "Then the cheeks soften and the corners gently rise into a small smile. "
                   "Keep the lips together along a fine line throughout; keep the same gaze direction. ")
    flow["8"]["inputs"]["prompt"] = prompt + flow["8"]["inputs"]["prompt"]
    return {**cue,"fps":fps,"hold_until_native_frame":hold,"response_pose_native_frame":settled if endpoint is not None else None,
            "response_image":endpoint,"guide":"native_H3_images","measurement":"requested guide frames; verify rendered take"}


def measured_opening(path, cue, wanted, fps):
    """Use the take's real trim handles when a closed-mouth expression starts late."""
    if not _closed_request(cue) or "笑" not in cue["action"]:
        return 0, {"status":"not_measured"}
    import av
    import numpy as np
    from . import face_pose
    rows=[]
    count=0
    with av.open(str(path)) as clip:
        for index,frame in enumerate(clip.decode(video=0)):
            count=index+1
            if index%2==0:
                m=face_pose.measure(frame.to_ndarray(format="rgb24"))
                rows.append((index,m.get("smile_score"),m.get("press_score"),m["state"]))
    if len(rows)<5 or any(row[1] is None or row[2] is None for row in rows):
        return 0, {"status":"face_unmeasured","samples":len(rows)}
    base=[r for r in rows if r[0]/fps<=.25]
    scores=np.asarray([r[1] for r in rows])
    baseline=float(np.median([r[1] for r in base]))
    delta=float(np.quantile(scores,.90))-baseline
    limit=baseline+max(.012,.20*delta)
    onset=next((rows[i][0] for i in range(len(rows)-2)
                if min(scores[i:i+3])>=limit and rows[i][3]!="open"),None)
    if onset is None:
        return 0, {"status":"no_resolved_expression_onset","samples":len(rows),
                   "baseline":round(baseline,5),"threshold":round(limit,5)}
    requested=round(cue["seconds"]*fps)
    start=max(0,min(count-wanted,onset-requested))
    return start,{"status":"measured","requested_seconds":cue["seconds"],"source_onset_frame":onset,
                  "selected_start_frame":start,"visible_onset_seconds":round((onset-start)/fps,4),
                  "frames_available":count,"samples":len(rows),"threshold":round(limit,5),
                  "method":"sustained_change_in_mouth_smile_score_three_samples"}

def _live_face_context(source, frames, landmarks):
    """Register consecutive real frames to the opening cheek/eye line before carrying over body motion."""
    import numpy as np
    from scipy import signal
    from numpy.lib.stride_tricks import sliding_window_view
    height,width = source.shape[:2]
    lips = landmarks[[61,291,0,17]]
    eyes = landmarks[[33,263]]
    span = max(np.linalg.norm(eyes[1]-eyes[0]),np.linalg.norm(lips[0]-lips[1]))
    left = max(0,int(min(eyes[:,0].min(),lips[:,0].min())-.55*span))
    right = min(width,int(max(eyes[:,0].max(),lips[:,0].max())+.55*span))
    top = max(0,int(eyes[:,1].min()-.48*span))
    bottom = min(height,int(.65*lips[:,1].min()+.35*eyes[:,1].max()))
    def luminance(im):
        return .30*im[...,0]+.59*im[...,1]+.11*im[...,2]
    original = luminance(source)[top:bottom,left:right]
    if original.size < 150 or original.std()<3:
        return [source], [[0,0,1.]]
    tpl = original-original.mean()
    accepted, tracks = [source], [[0,0,1.]]
    margin = max(3,round(.38*span))
    for frame in frames:
        l,r = max(0,left-margin), min(width,right+margin)
        t,b = max(0,top-margin), min(height,bottom+margin)
        region = luminance(frame[t:b,l:r])
        windows = sliding_window_view(region, tpl.shape)
        numerator = signal.correlate(region,tpl,mode="valid",method="fft")
        norms = windows.std(axis=(-2,-1))*np.sqrt(tpl.size)*np.linalg.norm(tpl)
        ncc = numerator/np.maximum(norms,1e-6)
        yy,xx = np.unravel_index(np.argmax(ncc),ncc.shape)
        score = float(ncc[yy,xx])
        dx,dy = int(l+xx-left),int(t+yy-top)
        if score < .94 or max(abs(dx),abs(dy)) >= margin:
            break
        aligned = np.asarray(Image.fromarray(frame).transform((width,height),Image.Transform.AFFINE,
                             (1,0,dx,0,1,dy),Image.Resampling.BILINEAR))
        if dx>0: aligned=aligned.copy(); aligned[:,-dx:]=frame[:,-dx:]
        if dx<0: aligned=aligned.copy(); aligned[:,:-dx]=frame[:,:-dx]
        if dy>0: aligned=aligned.copy(); aligned[-dy:]=frame[-dy:]
        if dy<0: aligned=aligned.copy(); aligned[:-dy]=frame[:-dy]
        accepted.append(aligned)
        tracks.append([dx,dy,round(score,4)])
    return accepted,tracks


def continuous_smile(opening,endpoint,pose,prior,destination,length,cue,fps=24):
    """Encode a full temporal H3 condition; only the separate sampled movie is delivered."""
    import av
    import numpy as np
    from pathlib import Path
    from . import face_pose
    from .recovery import digest
    if digest(opening)!=pose["opening_sha256"] or digest(endpoint)!=pose["endpoint_sha256"]:
        raise ValueError("表演开场或终点条件与本次工单不一致。")
    first,last = face_pose._rgb(opening),face_pose._rgb(endpoint)
    height,width=first.shape[:2]
    if last.shape!=first.shape:
        raise ValueError("两张表演条件图画幅不一致。")
    path=Path(destination)
    source=face_pose._rgb(path.parent/pose["input_file"])
    index=pose.get("source_frame")
    prior_frames=[]
    rate=None
    if prior is not None:
        if digest(prior)!=pose["request"]["prior_take_sha256"]:
            raise ValueError("表演时间参考与实际源片不一致。")
        with av.open(str(prior)) as movie:
            rate=float(movie.streams.video[0].average_rate)
            for i,f in enumerate(movie.decode(video=0)):
                if i<(index or 0):
                    continue
                rgb=f.to_ndarray(format="rgb24")
                if i==(index or 0):
                    if index is not None:
                        source=rgb
                    elif np.abs(rgb.astype(float)-source).mean()>12:
                        break
                elif i>(index or 0)+round(rate*length/fps):
                    break
                else:
                    prior_frames.append(rgb)
    if hashlib.sha256(source.tobytes()).hexdigest()!=pose["source_rgb_sha256"]:
        raise ValueError("表演条件的源画格不能从原图或原片重建。")
    xy=np.asarray(pose["source_landmarks_xy"])
    hold=round(cue["seconds"]*fps)
    settle=min(hold+round(.6*fps),length-1, round(cue["duration_seconds"]*fps)-1)
    if not 0<hold<settle:
        raise ValueError("表演停顿和微笑的过渡需要足够的帧数。")
    phases = np.linspace(0.,1.,settle-hold+1)
    phases = 1-(1-phases)**2
    if pose["method"]=="local_lip_closure_and_corner_lift":
        pair=face_pose._mouth_pair(source,xy,phases)
        if pair is None:
            raise ValueError("中间表演姿态未能从同一人物的闭唇轨迹重建。")
        poses=pair[0]
    else:
        native_faces=face_pose._faces([source])[0]
        if len(native_faces)!=1:
            raise ValueError("找不到原有闭唇条件的面部轮廓。")
        landmarks=np.asarray(native_faces[0]["landmarks_xy"],dtype=float)
        poses=[face_pose._lift_corners(first,landmarks,float(p))[0] for p in phases]
    poses[0],poses[-1]=first,last
    # Preserve motion seen in the source, with the mouth and jaw on the requested clock.
    live,tracking=_live_face_context(source,prior_frames,xy)
    observed=xy[[61,291,0,17]]
    mouth=max(np.linalg.norm(xy[61]-xy[291]),10.)
    xmid,ymid=observed.mean(axis=0)
    yy,xx=np.ogrid[:height,:width]
    radius=np.maximum(abs(xx-xmid)/(2.1*mouth),abs(yy-ymid)/(1.75*mouth))
    use_live=np.clip((radius-.72)/.28,0,1)[...,None]
    visible=min(length,round(cue["duration_seconds"]*fps))
    tmp=path.with_name(path.stem+".writing.mp4")
    try:
        with av.open(str(tmp),"w") as writer:
            stream=writer.add_stream("libx264rgb",rate=fps)
            stream.width,stream.height=width,height
            stream.pix_fmt="rgb24";stream.options={"crf":"0","preset":"fast"}
            for i in range(length):
                base=poses[min(max(i-hold,0),len(poses)-1)]
                if len(live)>1 and 0<i<length-1:
                    pos=(len(live)-1)*min(1.,i/max(1,visible-1))
                    lower=int(pos); upper=min(lower+1,len(live)-1)
                    actual=live[lower]*(1-(pos-lower))+live[upper]*(pos-lower)
                    # End exactly on the bound last image, after the visible interval.
                    fade=min(1.,(length-1-i)/max(1,length-visible))
                    base=np.uint8(np.clip(np.rint(base+(actual-source)*use_live*fade),0,255))
                raw=av.VideoFrame.from_ndarray(np.ascontiguousarray(base),format="rgb24")
                for packet in stream.encode(raw):
                    writer.mux(packet)
            for packet in stream.encode():
                writer.mux(packet)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return dict(mode="continuous_closed_smile_v2v",frames=length,fps=fps,hold_frame=hold,
                first_change_frame=hold+1,settled_frame=settle,hold_smile_through_frame=length-1,
                opening_sha256=digest(opening),endpoint_sha256=digest(endpoint),
                source_frame=index,source_video_sha256=pose["request"]["prior_take_sha256"],
                source_rgb_sha256=pose["source_rgb_sha256"],source_fps=rate,
                live_source_frames=len(live),tracked_offsets_xy_and_correlation=tracking,
                guide_sha256=digest(path),file=path.name,denoise=.08)

