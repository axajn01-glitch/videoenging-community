"""Select a real decoded H3 frame for a specified head direction."""
from fractions import Fraction
import json
from pathlib import Path
import secrets
import shutil

import numpy as np
from PIL import Image

from . import h3, media, face_pose
from .recovery import digest, write_json

MODEL="MiniMax H3 pose reference"


class NoMatchingPose(ValueError):
    """A completed video contains no sufficiently clear sustained matching pose."""


def fit(reference, instruction, size):
    from . import edit_guides
    import re
    with Image.open(reference) as src:
        from PIL import ImageOps
        frame=ImageOps.fit(src.convert("RGB"),size,method=Image.Resampling.LANCZOS)
    if re.search(r"推近|拉近|移近|zoom in|push in|reframe (?:much )?closer|tight .*close.up",instruction,re.I):
        frame,_,crop=edit_guides._push_in(reference,instruction,*size)
        return frame, crop["crop_xyxy"]
    return frame,None


def select(clip, expected, output, stop_at=None):
    import av
    from . import gaze_pose
    samples=[]
    images={}
    with av.open(str(clip)) as video:
        stream=video.streams.video[0]
        if Fraction(stream.average_rate)!=24:
            raise ValueError("转头参考片帧率不符。")
        batch=[]
        def examine():
            faces=face_pose._faces([image for _,image in batch])
            for (i, image), found in zip(batch,faces):
                obs=gaze_pose.inspect(image,found,expected)
                if obs.get("head_box_xyxy"):
                    l,t,r,b=obs["head_box_xyxy"]
                    roi=image[max(0,t):b,max(0,l):r]
                    if roi.size:
                        from scipy.ndimage import laplace
                        gray=Image.fromarray(roi).convert("L")
                        gray.thumbnail((110,110),Image.Resampling.BOX)
                        obs["detail_rms"]=round(float(np.std(laplace(np.asarray(gray,dtype=float)))),3)
                samples.append(dict(frame=i,**obs))
                if obs["state"]=="matched" and obs.get("detail_rms",0)>2.0:images[i]=image
            batch.clear()
        for i,frame in enumerate(video.decode(video=0)):
            if stop_at is not None and i>=stop_at:break
            if i%3!=0:continue
            batch.append((i,frame.to_ndarray(format="rgb24")))
            if len(batch)==3:examine()
        if batch:examine()
    runs=[]
    for i in sorted(images):
        if not runs or i!=runs[-1][-1]+3:runs.append([])
        runs[-1].append(i)
    valid=[seq for seq in runs if len(seq)>=2]
    if not valid:
        return None,samples
    best=max(valid,key=len)
    # Choose the center of a sustained matching span, not a single transient mesh fit.
    at=best[len(best)//2]
    Image.fromarray(images[at]).save(output)
    return at,samples


def natural_turn(reference, instruction, folder, progress, expected, *, seed=None):
    """Submit the native H3 graph from a clean source; preserve jobs across recovery."""
    folder=Path(folder);reference=Path(reference)
    folder.mkdir(parents=True,exist_ok=True)
    proof=folder/"receipt.json"; result=folder/"selected-pose.png"; clip=folder/"head-turn.mp4"
    record=json.loads(proof.read_bytes()) if proof.exists() else {}
    if record:
        if record["source_sha256"]!=digest(reference) or record["instruction"]!=instruction or record["expected"]!=expected:
            raise ValueError("转头参考工单已绑定另一参考或指令。")
        if (record.get("state")=="completed" and result.is_file() and clip.is_file()
                and digest(result)==record["output_sha256"] and digest(clip)==record["video_sha256"]):
            return result
    else:
        with Image.open(reference) as im:
            size=(480,640) if im.height>=im.width else (640,480)
        frame,crop=fit(reference,instruction,size)
        input_file=folder/"input.png"
        frame.save(input_file)
        record=dict(state="prepared", model=MODEL,source_file=str(reference),source_sha256=digest(reference),
                    input_file=input_file.name,input_sha256=digest(input_file),crop_xyxy=crop,
                    instruction=instruction,expected=expected,size=list(size),frames=56,
                    seed=secrets.randbits(32) if seed is None else seed)
        write_json(proof,record)
    image=folder/record["input_file"]
    if digest(image)!=record["input_sha256"]:raise ValueError("转头参考输入图已改变。")
    if not (clip.is_file() and record.get("video_sha256")==digest(clip)):
        api=None
        with media.GPU_LOCK:
            try:
                progress("正在用同一干净原图准备本机 H3 转头参考。")
                api,record["runtime"]=h3.start_service()
                bind=record.get("binding") or media._upload_image(api,image)
                if bind["sha256"]!=record["input_sha256"]:raise ValueError("转头参考输入绑定不符。")
                side=expected["side"]
                toward=(f"The subject lifts their eyes and turns steadily toward the {side} "
                        f"edge of the picture. Their nose and chin point to screen {side} in a clear three-quarter profile. "
                        "They settle and hold that horizontal gaze, eyes open.") if expected["stage"]=="after_turn" else (
                        "The person turns gently to face the camera and lowers their eyes toward the object in front. "
                        "Hold the neutral downward gaze.")
                prompt=("Locked-off camera. Natural continuous head motion. "+toward+
                        " Keep both hands resting on the table in their opening positions. The torso, foreground object, "
                        "clothing, background, lighting and camera remain still.")
                graph=h3.graph(prompt,bind["load_image"],record["seed"],*record["size"],record["frames"])
                record.update(state="sampling",binding=bind,prompt=prompt)
                write_json(proof,record)
                output=media._job(api,graph,folder,"head-turn",1500,progress,output_node="16")
                media.save_video(api,output,clip)
                info=media.probe_video(clip)
                if not info or [info["width"],info["height"]]!=record["size"] or int(info["nb_frames"])!=record["frames"]:
                    raise ValueError("实际转头参考片与请求的规格不符。")
                record.update(video=clip.name,video_sha256=digest(clip),stream=info,
                              prompt_id=json.loads((folder/"head-turn-job.json").read_bytes())["prompt_id"])
                write_json(proof,record)
            finally:
                if api:media._release_models(api)
    progress("正在逐帧核对真实转头参考的头向与眼神。")
    at,checks=select(clip,expected,result)
    record["samples"]=checks
    if at is None:
        record["state"]="pose_not_found"
        write_json(proof,record)
        raise NoMatchingPose("本次 H3 转头参考未测到连续符合方向的清晰人脸，短片和工单已保留。")
    record.update(state="completed",output_file=result.name,output_sha256=digest(result),
                  extracted_frame=at,selected_seconds=round(at/24,4))
    write_json(proof,record)
    return result


def before_from_turn(reference, folder, expected):
    """Recover a real pre-turn frame from the verified local pose reference clip."""
    ref=Path(reference);folder=Path(folder);proof=ref.parent/"receipt.json"
    if not proof.is_file():return None
    origin=json.loads(proof.read_bytes())
    if (origin.get("model")!=MODEL or digest(ref)!=origin.get("output_sha256") or
            origin.get("expected")!={"stage":"after_turn","side":expected["side"]}):
        return None
    clip=ref.parent/origin["video"]
    if not clip.is_file() or digest(clip)!=origin["video_sha256"]:
        raise ValueError("原生转头参考片校验失败。")
    folder.mkdir(parents=True,exist_ok=True)
    result=folder/"selected-pose.png"
    at,checks=select(clip,expected,result,stop_at=origin["extracted_frame"])
    if at is None:return None
    # Store a complete, auditable record with one original inference ID. The
    # local files are tiny and remain usable after project recovery or export.
    for name in (origin["video"],origin["input_file"],"head-turn-workflow.json","head-turn-job.json","head-turn-history.json"):
        src=ref.parent/name; dst=folder/name
        if not dst.exists() or digest(dst)!=digest(src):shutil.copyfile(src,dst)
    rec=dict(origin,expected=expected,source_file=str(ref),source_sha256=digest(ref),samples=checks,
             selected_seconds=round(at/24,4),extracted_frame=at,output_file=result.name,
             output_sha256=digest(result),reused_turn_prompt=origin["prompt_id"])
    write_json(folder/"receipt.json",rec)
    return result
