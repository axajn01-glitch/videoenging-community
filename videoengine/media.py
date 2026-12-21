"""Local reference, continuity-frame and video rendering for a versioned shot."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from functools import lru_cache
from fractions import Fraction
from urllib import error, parse

from PIL import Image, ImageOps
from . import compat07, h3

from benchmark.step2.run import DEFAULT_WORKFLOW, LocalComfy, mp4_descriptor, probe_video, save_video, write_json


ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "http://127.0.0.1:" + str(int(os.environ.get("VIDEOENGINE_WAN_PORT", 8193)))
# A video render may prepare an H3-Image expression guide on the same thread.
# Keep the card reserved across both stages while allowing that nested acquisition.
GPU_LOCK = threading.RLock()
# Ordinary video uses a 480-pixel short edge. Still images keep their own canvas.
DEFAULT_VIDEO_SIZE = (480, 640)
MODEL_FILES = {
    "diffusion_models/wan2.2_ti2v_5B_fp16.safetensors": "456f901338bd9eadbded3828b819109a9b68e8a525ca5cf8d0049a69fcfeca1e",
    "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors": "c3355d30191f1f066b26d93fba017ae9809dce6c627dda5f6a66eaa651204f68",
    "vae/wan2.2_vae.safetensors": "e40321bd36b9709991dae2530eb4ac303dd168276980d3e9bc4b6e2b75fed156",
}


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@lru_cache(maxsize=12)
def _model_sha(path, size, modified_ns):
    return _sha(path)


def _start_service():
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "start_media.py")], capture_output=True,
        encoding="utf-8", errors="replace", timeout=260,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(f"本机视频服务未就绪：{result.stderr.strip() or result.stdout.strip()}")
    api = LocalComfy(ENDPOINT)
    system = api.read("/system_stats")["system"]
    argv = system["argv"]
    model_root = Path(argv[argv.index("--models-directory") + 1])
    models = {}
    for relative, expected in MODEL_FILES.items():
        path = model_root / relative
        stat = path.stat()
        digest = _model_sha(path, stat.st_size, stat.st_mtime_ns)
        if digest != expected:
            raise RuntimeError(f"权重与实测版本不符：{path.name}")
        models[relative] = {"sha256": digest, "bytes": stat.st_size}
    return api, {
        "endpoint": ENDPOINT, "comfyui": system.get("comfyui_version"),
        "pytorch": system.get("pytorch_version"), "argv": argv, "models": models,
    }


class _LowCommit(RuntimeError):
    pass


def _available_commit():
    """Windows commitment remaining for this process, not free RAM or GPU memory."""
    if sys.platform != "win32":
        return None
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
            (key, ctypes.c_uint64) for key in
            ("total_ram", "free_ram", "limit", "available", "address", "free_address", "extended")
        ]

    state = MemoryStatus()
    state.length = ctypes.sizeof(state)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        return state.available
    return None


def _submit_job(api, graph, record, previous=None):
    # Only gate a NEW heavy H3 submission. Never cancel or delay a job already
    # in the queue and never replace its receipt on a failed preflight.
    if graph.get("16", {}).get("inputs", {}).get("filename_prefix") == "workbench/h3":
        available = _available_commit()
        if available is not None and available < 2 * 1024**3:
            raise _LowCommit(
                f"Windows 可用提交内存仅余 {available // 1024**2} MiB，低于 2 GiB 保护线。"
                "本次未提交新的视频任务。请保存并关闭暂时不用的大型程序，释放内存后再继续制作。"
            )
    job = {"prompt_id": str(uuid.uuid4()), "state": "submitting", "created_at": time.time()}
    if previous:
        job["previous_submissions"] = [*previous.get("previous_submissions", []),
                                      {k: v for k, v in previous.items() if k != "previous_submissions"}]
    write_json(record, job)
    body = json.dumps({"prompt": graph, "prompt_id": job["prompt_id"], "client_id": job["prompt_id"]}).encode()
    try:
        reply = api.read("/prompt", body)
    except (OSError, RuntimeError) as exc:
        cause = exc.__cause__
        rejected = isinstance(cause, error.HTTPError) and 400 <= cause.code < 500
        job.update(state="rejected" if rejected else "submission_unconfirmed", error=str(exc))
    else:
        job.update(prompt_id=reply["prompt_id"], state="accepted", accepted_at=time.time())
    write_json(record, job)
    return job


def _job(api, graph, dest, stage, seconds, progress, *, output_node="58"):
    record = dest / f"{stage}-job.json"
    workflow = dest / f"{stage}-workflow.json"
    resuming = record.is_file()
    if resuming:
        job = json.loads(record.read_text(encoding="utf-8"))
        if graph != json.loads(workflow.read_text(encoding="utf-8")):
            raise RuntimeError("此制作版本的请求内容已改变，请为修改后的镜头创建新版本。")
    else:
        write_json(workflow, graph)
        job = _submit_job(api, graph, record)
    if job["state"] in {"rejected", "failed"}:
        raise RuntimeError(f"本地任务未完成：{job.get('error', job['prompt_id'])}")
    if job["state"] == "complete":
        return job["server_output"]
    started = time.monotonic()
    deadline = started + seconds
    next_update = started + 30
    first_missing = None
    query_issue = ""
    warned = False
    failures = 0
    while time.monotonic() < deadline:
        prompt_id = job["prompt_id"]
        history_path = "/history/" + parse.quote(prompt_id, safe="")
        try:
            history = api.read(history_path).get(prompt_id)
            if resuming and not history:
                # A process restart can empty Comfy's in-memory queue and history.
                # Read history again after the queue to catch completion between the reads.
                queue = api.read("/queue")
                queued = any(entry[1] == prompt_id for k in ("queue_running", "queue_pending")
                             for entry in queue[k])
                if queued:
                    resuming = False
                else:
                    history = api.read(history_path).get(prompt_id)
                    if not history:
                        if first_missing is None:
                            first_missing = time.monotonic()
                        # An unacknowledged POST can still be in validation. Wait through a
                        # full local HTTP timeout before replacing it on this explicit retry.
                        if (job["state"] == "accepted" or job.get("accepted_at")
                                or time.monotonic() - first_missing >= 30):
                            progress("本地服务已无上次工单，正在按已保存的工作流续做当前镜头。")
                            job = _submit_job(api, graph, record, previous=job)
                            resuming = False
                            if job["state"] == "rejected":
                                break
                            continue
        except _LowCommit:
            raise
        except (OSError, RuntimeError) as exc:
            history = None
            first_missing = None
            # A lost request alone says nothing about inference. A process handle
            # from this exact launch can confirm exit without touching another worker.
            child = getattr(api, "runtime_process", None)
            code = child.poll() if child is not None else None
            if isinstance(code, int) and job["state"] != "rejected":
                number = code & 0xFFFFFFFF
                job.update(state="outcome_unconfirmed", service_exit={
                    "at": time.time(), "code": number, "prompt_id": prompt_id,
                })
                write_json(record, job)
                reason = "发生内存访问异常后" if number == 0xC0000005 else ""
                raise RuntimeError(
                    f"本地生成服务{reason}已退出（0x{number:08X}）。未收到生成结果，已保留工单和输入。"
                ) from exc
            failures += 1
            cause = getattr(exc, "reason", exc)
            if isinstance(cause, ConnectionRefusedError):
                query_issue = "本地生成服务拒绝连接"
            elif isinstance(cause, TimeoutError):
                query_issue = "查询本地生成服务超时"
            else:
                query_issue = "暂时无法读取本地生成服务的任务状态"
        else:
            failures = 0
            query_issue = ""
        if history:
            status = history["status"]
            write_json(dest / f"{stage}-history.json", history)
            if not status.get("completed") or status.get("status_str") != "success":
                details = [data.get("exception_message", "") for kind, data in status.get("messages", [])
                           if kind == "execution_error"]
                details += [f"生成中断（{data.get('node_type', stage)}）"
                            for kind, data in status.get("messages", []) if kind == "execution_interrupted"]
                job.update(state="failed", error=" ".join(details) or status.get("status_str", "failed"))
                write_json(record, job)
                label = {"reference": "参考图", "first-frame": "镜头首帧",
                         "video": "源视频"}.get(stage, stage)
                raise RuntimeError(f"本地{label}生成失败：{job['error']}")
            if stage in {"reference", "first-frame"}:
                item = history["outputs"]["58"]["images"][0]
                if item.get("type") != "output" or not item["filename"].lower().endswith(".png"):
                    raise RuntimeError("参考图任务没有返回 PNG。")
                output = {key: item.get(key, "") for key in ("filename", "subfolder", "type")}
            else:
                output = mp4_descriptor(history, output_node)
            job.update(state="complete", server_output=output, finished_at=time.time())
            write_json(record, job)
            return output
        now = time.monotonic()
        if now >= next_update or (not warned and failures >= 3) or (warned and not query_issue):
            warned = bool(query_issue)
            if query_issue:
                progress(f"{query_issue}，正在重查原工单，请勿重复提交。")
            elif stage.startswith("motion-"):
                progress(f"正在生成第 {int(stage.split('-')[1])}/2 段连续动作。")
            elif stage == "video":
                minutes, remainder = divmod(int(now - started), 60)
                available = _available_commit() if output_node == "16" else None
                hint = ""
                if available is not None and available < 2 * 1024**3:
                    hint = "Windows 可用提交内存不足 2 GiB，请保存并关闭暂时不用的大型程序。"
                progress(f"正在等待本地视频任务完成。已等待 {minutes}:{remainder:02d}。{hint}")
            else:
                progress("正在等待本地图像生成。")
            next_update = time.monotonic() + 30
        time.sleep(min(1 + failures, 5, max(0, deadline - time.monotonic())))
    if job["state"] == "rejected":
        raise RuntimeError(f"本地服务拒绝工作流：{job['error']}")
    job.update(state="outcome_unconfirmed", last_timeout={
        "at": time.time(), "query_issue": query_issue, "consecutive_errors": failures,
    })
    write_json(record, job)
    reason = f"{query_issue}。" if query_issue else ""
    raise TimeoutError(f"{reason}尚未收到本地任务 {prompt_id} 的结果，已保留工单，可按同一工单查询。")


def _dimensions(shot):
    trial = compat07.trial_spec(shot)
    size = trial[:2] if trial else DEFAULT_VIDEO_SIZE
    return size[::-1] if shot.get("aspect_ratio") == "横屏" else size


def _single_h3_frames(shot):
    trial = compat07.trial_spec(shot)
    return trial[2] if trial else 124


def _sequence(shot):
    return shot.get("sequence_length", 1) > 1


def _wide_framing(framing):
    return any(word in framing.casefold() for word in (
        "全景", "远景", "广角", "全身", "wide shot", "long shot", "full shot", "full-body", "full body"))


def _asset_framing(path, digest):
    record = path.with_name("receipt.json")
    if record.is_file():
        data = json.loads(record.read_text(encoding="utf-8"))
        for role in ("first_frame", "video"):
            asset = data.get(role, {})
            if asset.get("file") == path.name and asset.get("sha256") == digest:
                return data["request"]["shot"].get("framing", "")
    return ""


def _framing_size(description):
    text = description.casefold()
    if _wide_framing(text):
        return 1.0
    if any(word in text for word in ("特写", "extreme close")):
        return 1.8
    if any(word in text for word in ("近景", "近拍", "近距离", "close-up", "close up")):
        return 1.63
    if any(word in text for word in ("中景", "中镜", "medium", "mid shot", "mid-shot")):
        return 1.45
    return None


def _source_format(shot):
    if not _sequence(shot):
        return 65, 24
    seconds = float(shot["duration_seconds"])
    if not 1 <= seconds <= 8:
        raise ValueError("本机多镜配置支持每镜 1 到 8 秒，请将较长动作拆成短镜头。")
    fps = 16
    # Add four frames for the editor. Wan's temporal VAE accepts lengths 4n+1.
    frames = 4 * math.ceil(((seconds * fps) + 4 - 1) / 4) + 1
    return frames, fps


def _video_backend(shot, prior_take):
    requested = shot.get("video_model")
    if requested in {"h3", "wan"}:
        return requested
    if prior_take:
        prior = Path(prior_take)
        origin = prior.with_name("receipt.json")
        if origin.is_file():
            previous = json.loads(origin.read_text(encoding="utf-8"))
            if previous.get("video_backend") == "h3" and previous.get("video", {}).get("sha256") == _sha(prior):
                return "h3"
        return "wan"
    if shot.get("reuse_first_beat") or shot.get("mirror_handedness"):
        return "wan"
    action = shot.get("confirmed_shot") or shot.get("action") or shot.get("video_prompt") or ""
    person = re.search(r"女孩|男孩|女人|男人|女子|男子|女士|先生|年轻人|老人|孩子|人物|主角|左手|右手|她|他|\b(?:woman|girl|boy|man|person)\b", action, re.I)
    reaction = re.search(r"抬眼|转头|扭头|回头|转向|望向|看向|循声|turns? (?:her|his|their) head|raises? (?:her|his|their) eyes", action, re.I)
    lift = re.search(r"拿起|提起|举起|端起|提杯|举杯|lift", action, re.I)
    place = re.search(r"放回|放下|落桌|set.{0,12}down|place.{0,16}back", action, re.I)
    cup = re.search(r"杯|\b(?:cup|mug)\b", action, re.I)
    exit_action = re.search(r"起身离开|站起|走出|跑出|walks? (?:away|out)|stands? up", action, re.I)
    supported = person and not exit_action and (reaction or (cup and lift and place))
    return "h3" if supported and h3.installed() else "wan"


def _release_models(api):
    if api:
        try:
            queue = api.read("/queue")
            if not queue.get("queue_running") and not queue.get("queue_pending"):
                api.read("/free", b'{"unload_models":true,"free_memory":true}')
        except (OSError, RuntimeError, ValueError):
            pass


def _held_wait(shot):
    """Only a static, seated waiting beat can inherit its opening pose through the cut."""
    action = shot.get("confirmed_shot") or shot.get("action") or shot.get("i2v_motion_prompt") or ""
    if shot.get("retake_instruction"):
        action += " " + shot["retake_instruction"]
    camera = action + " " + (shot.get("camera") or "") + " " + (shot.get("framing") or "")
    waiting = re.search(
        r"静候|静坐|安静.{0,4}等|等人|坐.{0,14}(?:等待|等候)|remain.{0,15}seated|sits?.{0,12}waiting",
        action,
        re.I,
    )
    seated = re.search(
        r"坐|落座|\bseat(?:ed)?\b|\bsits?\b", action + " " + (shot.get("start_state") or ""), re.I
    )
    locked = re.search(r"固定|定机位|锁定|locked.off|fixed|tripod", camera, re.I)
    positive = re.sub(
        r"(?:不要|不能|不许|别|勿|不再|不)(?:起身|站起|离开|迈步|转头|抬眼|抬头|伸手|拿起|提起|举起)",
        "",
        action,
    )
    transition = re.search(
        r"然后|随后|接着|再|突然|起身|站起|离开|迈步|转头|抬眼|抬头|伸手|拿起|提起|举起|"
        r"\b(?:then|stand|rise|walk|turn|lift|reach|raise)\w*\b",
        positive,
        re.I,
    )
    return bool(waiting and seated and locked and not transition)


def _motion_text(shot, beat_index=None):
    """The opening image already anchors appearance. Condition only the action being sampled."""
    if beat_index is not None:
        translated = shot.get("i2v_beat_prompts")
        if (isinstance(translated, list) and len(translated) == len(shot["motion_beats"])
                and all(isinstance(value, str) and value.strip() for value in translated)):
            action = translated[beat_index]
        else:
            action = shot["motion_beats"][beat_index]
    else:
        action = (shot.get("i2v_motion_prompt") or shot.get("confirmed_shot") or shot.get("action")
                  or shot.get("video_prompt") or shot.get("motion_prompt") or shot.get("prompt") or shot.get("title"))
    if not isinstance(action, str):
        raise ValueError("镜头缺少动作描述。")
    if not shot.get("_legacy_motion"):
        from .planner import picture_action
        action = picture_action(action)
    action = re.sub(r"^[^。！？：:]{1,12}[：:]", "", action.strip())
    # Older saved plans have no separate action-only translation. Avoid prompting
    # a repeated opening pose when the confirmed action explicitly reverses it.
    action = re.sub(r"(低头|垂头)(?:等待|等候)?[，,](?=[^。]*(?:抬头|仰起头|抬起头))", "", action)
    camera = shot.get("camera") or ""
    if camera and not re.search(r"镜头|机位|camera|tripod|locked.off", action, re.I):
        if re.search(r"固定|不进行运镜|不进行移动|fixed|locked.off|tripod", camera, re.I):
            directive = "Locked-off camera." if action.isascii() else "固定机位。"
        else:
            directive = next((part.strip() for part in re.split(r"[。；，,;]", camera)
                              if re.search(r"跟拍|跟随|推进|拉远|摇摄|横移|推轨|摇镜|pan\b|dolly|track|zoom",
                                           part, re.I)), "")
        if directive:
            action = action.rstrip("。 .") + (". " if action.isascii() else "。") + directive
    if shot.get("handoff_motion"):
        action += " " + shot["handoff_motion"]
    return action


def _mirror_directions(text):
    def swap(match):
        raw = match.group()
        if raw == "左":
            return "右"
        if raw == "右":
            return "左"
        lower = raw.lower()
        swapped = ("right" + lower[4:]) if lower.startswith("left") else ("left" + lower[5:])
        if raw.isupper():
            return swapped.upper()
        return swapped.capitalize() if raw[0].isupper() else swapped
    return re.sub(r"左(?!右)|(?<!左)右|\b(?:left(?!\s+(?:behind|alone|on\b|in\b))|right(?!\s+(?:now|away)))"
                  r"(?:ward[s]?|most)?\b", swap, text, flags=re.I)


def _graph(shot, stage, seed, *, beat_index=None):
    graph = json.loads(DEFAULT_WORKFLOW.read_text(encoding="utf-8"))
    if compat07.enabled():
        for node in graph.values():
            if node["class_type"] == "CLIPLoader":
                node["inputs"]["device"] = compat07.clip_device()
    width, height = _dimensions(shot)
    graph["55"]["inputs"].update(width=width, height=height)
    if stage == "reference":
        prompt = (shot.get("first_frame_prompt") or shot.get("visual_prompt") or shot.get("image_prompt")
                  or shot.get("prompt") or shot.get("title"))
        if _sequence(shot) and shot.get("i2v_opening_direction"):
            appearance = [shot["references"][role] for role in shot.get("reference_roles", [])
                          if shot.get("references", {}).get(role)]
            prompt = "。".join([*appearance, shot["i2v_opening_direction"]])
        del graph["55"]["inputs"]["start_image"], graph["56"], graph["57"]
        graph["55"]["inputs"]["length"] = 1
        graph["58"] = {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "step3/reference"}}
        negative = "字幕，水印，文字，畸形，模糊，重复主体，拼贴"
    else:
        prompt = (shot.get("video_prompt") or shot.get("motion_prompt") or shot.get("prompt")
                  or shot.get("action") or shot.get("title"))
        graph["58"]["inputs"]["filename_prefix"] = "step3/video"
        negative = "字幕，水印，画面切换，额外肢体，形体扭曲，动作跳变"
        if not _sequence(shot):
            negative += "，主体消失"
        else:
            prompt = _motion_text(shot, beat_index)
            if re.search(r"抬头|转头|转向|走出|离开|起身|站起|拿起|放回|提起|松开|握住|"
                         r"\b(?:turn|lift|raise|rotate|walk|release|grip|stand|rise|exit|step|lower)\w*\b",
                         prompt, re.I):
                negative += "，静止不动，僵硬姿势，静态照片"
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("镜头缺少画面描述。")
    if _sequence(shot):
        graph["58"]["inputs"]["filename_prefix"] = "sequence/" + stage
        if stage == "video":
            frames, fps = _source_format(shot)
            graph["55"]["inputs"]["length"] = frames
            graph["57"]["inputs"]["fps"] = fps
        elif _wide_framing(shot.get("framing", "")):
            prompt = "摄影机退远的全景，画面两侧留出可以行走的场地，交代主体与周围环境的位置关系。" + prompt
            if "character" in shot.get("reference_roles", []):
                prompt += "。主体全身从头到脚和脚下的地面都在画内，头顶留有空间。"
            negative += "，大头照，脸部特写，胸像，紧贴主体取景，裁掉脚部"
    excluded = shot.get("negative_prompt", "").strip()
    if stage == "video" and shot.get("mirror_handedness"):
        prompt, excluded = _mirror_directions(prompt), _mirror_directions(excluded)
    graph["6"]["inputs"]["text"] = prompt.strip()
    graph["7"]["inputs"]["text"] = "，".join(filter(None, [negative, excluded]))
    graph["3"]["inputs"]["seed"] = seed
    return graph


def _snapshot_reference(api, shot, dest, source, receipt, progress):
    dimensions = _dimensions(shot)
    previous = receipt.get("reference")
    first_frame = receipt.get("first_frame")
    if previous and first_frame:
        ref, frame = dest / previous["file"], dest / first_frame["file"]
        if ref.is_file() and frame.is_file() and _sha(ref) == previous["sha256"] and _sha(frame) == first_frame["sha256"]:
            with Image.open(frame) as stored:
                # Keep an already submitted job bound to its original bytes.
                if not getattr(stored, "is_animated", False) or (dest / "video-job.json").is_file():
                    return ref, frame, previous, first_frame["transform"]
    if source:
        with Image.open(source) as im:
            ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(im.format)
            im.verify()
        if not ext:
            raise ValueError("参考图支持 PNG、JPEG 或 WebP。")
        ref = dest / ("reference-original." + ext)
        digest = _sha(source)
        if source.resolve() != ref.resolve():
            if ref.exists() and _sha(ref) != digest:
                raise ValueError("此版本已绑定另一张参考图。")
            if not ref.exists():
                temp = ref.with_suffix(".partial")
                shutil.copyfile(source, temp)
                temp.replace(ref)
        meta = {"source": "user_upload", "original_name": source.name, "sha256": digest}
    else:
        graph = _graph(shot, "reference", receipt["seed"])
        output = _job(api, graph, dest, "reference", 420, progress)
        ref = dest / "reference-generated.png"
        temp = ref.with_suffix(".partial")
        with api.open("/view?" + parse.urlencode(output), timeout=60) as response, temp.open("wb") as writer:
            shutil.copyfileobj(response, writer)
        with Image.open(temp) as im:
            if im.format != "PNG" or im.size != dimensions:
                raise ValueError("本机返回的参考图尺寸或编码异常。")
            im.verify()
        temp.replace(ref)
        meta = {"source": "wan_text_to_single_frame", "workflow": "reference-workflow.json",
                "job": "reference-job.json", "sha256": _sha(ref), "prompt": graph["6"]["inputs"]["text"]}
    meta["file"] = ref.name
    with Image.open(ref) as im:
        animated = getattr(im, "is_animated", False)
        if animated:
            im.seek(0)
        oriented = ImageOps.exif_transpose(im)
        if not animated and oriented.size == dimensions and im.getexif().get(274, 1) == 1:
            return ref, ref, meta, "original"
        frame = dest / "first-frame.png"
        fitted = ImageOps.pad(oriented.convert("RGB"), dimensions, method=Image.Resampling.LANCZOS,
                              color=(24, 24, 24), centering=(0.5, 0.5))
        temp = frame.with_suffix(".partial")
        fitted.save(temp, format="PNG")
        temp.replace(frame)
    width, height = dimensions
    transform = f"exif-orient; fit entire image inside {width}x{height}; centered neutral padding"
    if animated:
        transform = "extract animation frame 0 (F0) into a static PNG; " + transform
    return ref, frame, meta, transform


def _upload_image(api, path):
    digest = _sha(path)
    ext = path.suffix.lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".mp4": "video/mp4"}[ext]
    uploaded = api.upload(path.read_bytes(), "s3_" + digest + ext, mime)
    stored = Path(uploaded)
    subfolder = stored.parent.as_posix() if stored.parent != Path(".") else ""
    query = parse.urlencode({"filename": stored.name, "subfolder": subfolder, "type": "input"})
    with api.open("/view?" + query, timeout=60) as readback:
        if hashlib.sha256(readback.read()).hexdigest() != digest:
            raise RuntimeError("生成服务收到的图像与指定素材版本不一致。")
    return {"load_image": uploaded, "sha256": digest}


def _extract_frame(video, index, target):
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(video),
                    "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", str(target)],
                   check=True, capture_output=True, timeout=90)


def _mirror_image(source, path):
    staged = path.with_suffix(".partial")
    with Image.open(source) as image:
        ImageOps.mirror(image.convert("RGB")).save(staged, format="PNG")
    staged.replace(path)
    return path


def _restore_display_video(source, target):
    staged = target.with_suffix(".partial.mp4")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-vf", "hflip",
                    "-an", "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "16", "-preset", "fast",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(staged)],
                   check=True, capture_output=True, timeout=120)
    staged.replace(target)


def _sequence_frame(api, shot, dest, source, previous, receipt, progress):
    continuity = receipt.get("continuity", {})
    if continuity.get("prepared") and receipt.get("first_frame"):
        ref, frame = (dest / receipt[role]["file"] for role in ("reference", "first_frame"))
        if (ref.is_file() and frame.is_file() and _sha(frame) == receipt["first_frame"]["sha256"]
                and _sha(ref) == receipt["reference"]["sha256"]):
            return ref, frame, receipt["reference"], receipt["first_frame"]["transform"]

    ref, base, meta, transform = _snapshot_reference(api, shot, dest, source, {"seed": receipt["seed"]}, progress)
    if source and shot["sequence_index"] > 1:
        meta["source"] = "sequence_anchor"
    anchors = shot.get("references", {})
    continuity.update(start_state=shot.get("start_state"), end_state=shot.get("end_state"),
                      reference_roles={key: anchors[key] for key in shot.get("reference_roles", [])
                                       if anchors.get(key)}, framing=shot.get("framing", ""))
    receipt["continuity"] = continuity
    if not source:
        # This is the first appearance of these subjects. The generated still becomes
        # the immutable visual anchor for later shots that share their roles.
        continuity.update(prepared=True, anchor_sha256=meta["sha256"])
        return ref, base, meta, transform

    framing = (shot.get("framing") or "").casefold()
    wide = _wide_framing(framing)
    base_framing = _asset_framing(source, meta["sha256"])
    previous_framing = _asset_framing(previous, receipt["request"]["previous_sha256"]) if previous else ""
    # Returning to a wide setup needs the established location, which a preceding
    # detail shot can no longer provide. Otherwise carry the previous on-screen pose.
    if previous and (not wide or (shot.get("mirror_handedness") and _wide_framing(previous_framing))):
        stream = probe_video(previous)
        if not stream:
            raise RuntimeError("衔接上一镜需要本机 ffprobe 读取源片帧数。")
        index = int(stream["nb_frames"]) - 1
        base = dest / "previous-last-frame.png"
        _extract_frame(previous, index, base)
        base_framing = previous_framing
        continuity["previous_end"] = {"video_sha256": receipt["request"]["previous_sha256"],
                                      "frame_index": index, "file": base.name, "sha256": _sha(base)}

    # A modest optical crop retains the identified subject and prop together. The
    # image-to-image pass changes the actual opening pose/lighting with the shot prompt.
    base_size, target_size = _framing_size(base_framing), _framing_size(framing)
    if shot.get("mirror_handedness") and "previous_end" in continuity and base_size and base_size == target_size:
        continuity.update(prepared=True, anchor_sha256=meta["sha256"],
                          opening_source="previous_end", previous_framing=base_framing)
        return ref, base, meta, "沿用同景别上一镜实际末帧"
    scale = max(1.0, target_size / base_size) if base_size and target_size else 1.0
    guide = dest / "composition-guide.png"
    with Image.open(base) as im:
        width, height = im.size
        dx, dy = round(width * (1 - 1 / scale) / 2), round(height * (1 - 1 / scale) / 2)
        box = (dx, dy, width - dx, height - dy)
        im.convert("RGB").resize(_dimensions(shot), Image.Resampling.LANCZOS, box=box).save(guide)
    guide_sha = _sha(guide)
    binding = continuity.get("guide", {})
    if binding.get("sha256") != guide_sha:
        binding = _upload_image(api, guide)
    continuity.update(anchor_sha256=meta["sha256"],
                      guide=dict(binding, file=guide.name, base_sha256=_sha(base), crop_box=list(box),
                                 base_framing=base_framing, zoom=scale))
    write_json(dest / "receipt.json", receipt)
    graph = _graph(shot, "reference", receipt["seed"])
    graph["56"] = {"class_type": "LoadImage", "inputs": {"image": binding["load_image"]}}
    graph["55"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["56", 0], "vae": ["39", 0]}}
    graph["58"]["inputs"]["filename_prefix"] = "sequence/opening"
    graph["3"]["inputs"].update(denoise=0.36, steps=16)
    progress("正在用连续性参考与本镜起始姿态制作首帧。")
    output = _job(api, graph, dest, "first-frame", 600, progress)
    frame = dest / "opening.png"
    temp = frame.with_suffix(".partial")
    with api.open("/view?" + parse.urlencode(output), timeout=60) as response, temp.open("wb") as writer:
        shutil.copyfileobj(response, writer)
    with Image.open(temp) as im:
        if im.format != "PNG" or im.size != _dimensions(shot):
            raise ValueError("本镜开场图的尺寸或编码异常。")
        im.verify()
    temp.replace(frame)
    continuity.update(prepared=True, frame_job="first-frame-job.json", frame_workflow="first-frame-workflow.json")
    return ref, frame, meta, "按景别取景后，使用本镜起始姿态提示和 Wan 图生图制作首帧"


def _join_beats(paths, target, fps, expected):
    # The second inference starts on the final frame of the first. Drop just
    # that duplicated source instant and retain every other frame in order.
    staged = target.with_suffix(".partial.mp4")
    filters = ("[0:v]setpts=PTS-STARTPTS[a];"
               "[1:v]trim=start_frame=1,setpts=PTS-STARTPTS[b];"
               "[a][b]concat=n=2:v=1:a=0[v]")
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(paths[0]),
               "-i", str(paths[1]), "-filter_complex", filters, "-map", "[v]", "-an",
               "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "16", "-preset", "fast",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(staged)]
    result = subprocess.run(command, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError("连续动作合成失败：" + result.stderr.decode("utf-8", "replace")[-600:])
    stream = probe_video(staged)
    if (not stream or int(stream["nb_frames"]) != expected
            or Fraction(stream["avg_frame_rate"]) != fps):
        raise ValueError("连续动作合成的帧数或帧率与两个源片不符。")
    staged.replace(target)
    return stream


def _condition_last_frame(graph, binding):
    """Reuse the native first/last latent and temporal mask tested with this same VAE."""
    template = json.loads((ROOT / "benchmark/step2/workflow-guided.json").read_text(encoding="utf-8"))
    video = graph["55"]["inputs"]
    graph["86"] = {"class_type": "LoadImage", "inputs": {"image": binding["load_image"]}}
    for node in ("87", "88", "89", "90", "91", "92", "93", "94"):
        graph[node] = template[node]
    graph["87"]["inputs"].update(width=video["width"], height=video["height"])
    # One opening and one end latent stay fixed, the internal 4-frame groups are sampled.
    graph["90"]["inputs"]["batch_size"] = (video["length"] - 1) // 4 - 1
    graph["3"]["inputs"]["latent_image"] = ["94", 0]


def _adopt_first_beat(donor, dest, shot, receipt):
    old = json.loads((donor / "receipt.json").read_text(encoding="utf-8"))
    frames, fps = _source_format(shot)
    count = 4 * math.ceil((frames - 1) / 8) + 1
    part = dict(old["motion_parts"]["motion-01"])
    if (len(shot.get("motion_beats", [])) != 2 or old["state"] != "completed"
            or bool(shot.get("mirror_handedness")) != bool(old.get("model_first_frame"))):
        raise ValueError("复用第一段需要同一显示方向、已完成的双段镜头。")

    def copy_verified(name, destination, expected=None):
        source = (donor / name).resolve()
        source.relative_to(donor)
        if expected and _sha(source) != expected:
            raise ValueError(f"选择复用的素材校验失败：{name}")
        path = dest / destination
        staged = path.with_suffix(".partial")
        shutil.copyfile(source, staged)
        staged.replace(path)
        return path

    meta = dict(old["reference"])
    ref = copy_verified(meta["file"], "adopted-reference" + Path(meta["file"]).suffix, meta["sha256"])
    meta["file"] = ref.name
    first = old["first_frame"]
    frame = copy_verified(first["file"], "adopted-opening" + Path(first["file"]).suffix, first["sha256"])
    input_sha = old.get("model_first_frame", first)["sha256"]
    if old["video_input"]["sha256"] != input_sha or part["input"]["sha256"] != input_sha:
        raise ValueError("所选第一段的实际模型输入与开场不一致。")
    path = copy_verified(part["file"], "motion-01.mp4", part["sha256"])
    stream = probe_video(path)
    if (not stream or int(stream["nb_frames"]) != count or Fraction(stream["avg_frame_rate"]) != fps
            or (stream["width"], stream["height"]) != _dimensions(shot)):
        raise ValueError("所选第一段的帧率、画幅或长度与本次镜头不一致。")
    job_path = copy_verified(part["job"], "reused-motion-01.json")
    workflow = copy_verified(part["workflow"], "reused-motion-01-workflow.json")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    graph = json.loads(workflow.read_text(encoding="utf-8"))
    if (job["state"] != "complete" or not job["prompt_id"]
            or graph["56"]["inputs"]["image"] != part["input"]["load_image"]):
        raise ValueError("所选第一段原始工单与首帧绑定不一致。")
    part.update(file=path.name, job=job_path.name, workflow=workflow.name,
                reused_prompt_id=job["prompt_id"], source_receipt_sha256=receipt["request"]["reuse_receipt_sha256"])
    part["input"] = dict(part["input"], file="model-opening.png" if old.get("model_first_frame") else frame.name)
    receipt.setdefault("motion_parts", {})["motion-01"] = part
    receipt["continuity"] = {"opening_source":"adopted_first_beat", "source_directory": str(donor),
                             "original_opening_sha256": first["sha256"]}
    return ref, frame, meta, "沿用选定第一段真实开场"


def _render_beats(api, shot, dest, receipt, progress):
    frames, fps = _source_format(shot)
    first = 4 * math.ceil((frames - 1) / 8) + 1
    lengths = (first, frames - first + 1)
    parts = receipt.setdefault("motion_parts", {})
    opening = dest / receipt.get("model_first_frame", receipt["first_frame"])["file"]
    jobs, workflows, sources = [], [], []
    beats = shot["motion_beats"]
    for index, (description, count) in enumerate(zip(beats, lengths), 1):
        stage = f"motion-{index:02}"
        part = parts.setdefault(stage, {})
        if index == 1 and part.get("reused_prompt_id"):
            sources.append(dest / part["file"])
            continue
        if index == 2:
            opening = dest / "motion-01-end.png"
            _extract_frame(sources[0], lengths[0] - 1, opening)
        digest = _sha(opening)
        binding = receipt["video_input"] if index == 1 else part.get("input", {})
        if binding.get("sha256") != digest:
            binding = _upload_image(api, opening)
        part.update(input={**binding, "file": opening.name}, frames=count, fps=fps, beat=description)
        graph = _graph(shot, "video", (receipt["seed"] + index - 1) % (2**32), beat_index=index - 1)
        graph["55"]["inputs"]["length"] = count
        graph["56"]["inputs"]["image"] = binding["load_image"]
        graph["58"]["inputs"]["filename_prefix"] = "sequence/" + stage
        if index == len(beats) and shot.get("return_to_opening"):
            target = {**receipt["video_input"], "file": parts["motion-01"]["input"]["file"]}
            part["end_target"] = {**target, "source": "first_beat_opening",
                                  "display_sha256": receipt["first_frame"]["sha256"]}
            _condition_last_frame(graph, target)
        jobs.append(stage + "-job.json")
        workflows.append(stage + "-workflow.json")
        receipt.update(state="video_pending", video_jobs=list(jobs))
        write_json(dest / "receipt.json", receipt)
        path = dest / (stage + ".mp4")
        if not path.is_file() or _sha(path) != part.get("sha256"):
            progress(f"正在连续拍摄第 {index}/2 段动作。")
            output = _job(api, graph, dest, stage, 1200, progress)
            save_video(api, output, path)
            stream = probe_video(path)
            if (not stream or int(stream["nb_frames"]) != count or Fraction(stream["avg_frame_rate"]) != fps
                    or (stream["width"], stream["height"]) != _dimensions(shot)):
                raise RuntimeError(f"第 {index} 段动作的源片规格与请求不符。")
            part.update(file=path.name, sha256=_sha(path), job=jobs[-1], workflow=workflows[-1],
                        stream=stream)
            write_json(dest / "receipt.json", receipt)
        sources.append(path)
    video = dest / ("model-shot.mp4" if shot.get("mirror_handedness") else "shot.mp4")
    _join_beats(sources, video, fps, frames)
    receipt["join"] = {"source_frames": list(lengths), "fps": fps, "output_frames": frames,
                       "retained_ranges": [[0, first], [1, lengths[1]]], "range_end": "exclusive",
                       "handoff_frame_index": first - 1, "handoff_sha256": parts["motion-02"]["input"]["sha256"]}
    provenance = {"jobs": jobs, "workflows": workflows}
    if parts["motion-01"].get("reused_prompt_id"):
        provenance["reused_prompt_ids"] = [parts["motion-01"]["reused_prompt_id"]]
    return provenance


def h3_timeline_source(native, destination, fps):
    """Convert the entire H3 take at its original speed, retaining the real trim handles."""
    destination = Path(destination)
    staged = destination.with_suffix(".partial.mp4")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(native),
            "-an",
            "-vf",
            f"fps={fps}",
            "-c:v",
            "libx264",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            str(staged),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    info = probe_video(staged)
    native_info = probe_video(native)
    if not info or not native_info or Fraction(info["avg_frame_rate"]) != fps:
        raise ValueError("H3 源片转换后的时间基无效。")
    expected = Fraction(int(native_info["nb_frames"]) * fps) / Fraction(native_info["avg_frame_rate"])
    if abs(int(info["nb_frames"]) - expected) > Fraction(1, 2):
        raise ValueError("H3 源片转换时丢失了可用的镜尾。")
    staged.replace(destination)
    return info


def _h3_retake_control(api, graph, source, dest, shot, receipt, mirrored, progress, native_frames):
    from . import retake

    filename = dest / "h3-retake-timing-guide.mp4"
    data = receipt.get("timing_guide")
    if not data or not filename.is_file() or _sha(filename) != data["sha256"]:
        progress("正在从原版提取接触前的手位与实际放回姿态。")
        visible = min(native_frames, round(float(shot["duration_seconds"]) * 24))
        data = retake.prepare_guide(source, filename, shot, visible, 24, mirrored, short_clip_anchor=True)
        start, end = data["guided_pause_frames"]
        # Whole donor frames preserve all fingers, sleeve and background. Let
        # the video model generate the motion between the two open-gap poses.
        anchors = [
            {"role": "precontact_hover_start", "frame": start, "length": 1},
            {"role": "precontact_hover_end", "frame": end, "length": 1},
        ]
        travel = retake.cup_travel(filename, 0, visible, 24, shot.get("references", {}).get("prop", ""))
        if travel and travel["peak_lift_frame"] >= end + 3:
            for role, key, fraction in (
                ("lifted_pose", "peak_lift_frame", 0.62),
                ("descending_pose", "descending_halfway_frame", 0.745),
                ("placed_pose", "set_down_frame", 0.845),
            ):
                at = max(anchors[-1]["frame"] + 3, round(fraction * (visible - 1)))
                if at < visible - 3:
                    anchors.append({"role": role, "guide_frame": travel[key], "frame": at, "length": 1})
        if visible - 1 > anchors[-1]["frame"] + anchors[-1]["length"]:
            anchors.append({"role": "original_end_pose", "frame": visible - 1, "length": 1})
        for anchor in anchors:
            anchor["original_source_frame"] = data["whole_source_frame_indices"][
                anchor.get("guide_frame", anchor["frame"])
            ]
        binding = _upload_image(api, filename)
        data.update(
            binding,
            file=filename.name,
            source_sha256=_sha(source),
            fps=24,
            native_h3_anchors=anchors,
            observed_prop_travel=travel,
        )
        receipt["timing_guide"] = data
    h3.condition_retake(graph, data["load_image"], data["native_h3_anchors"])


def _settled_pose(api, graph, shot, selected, dest, first, receipt, mirrored, progress, visible, prior_take):
    import numpy as np

    selection = shot["reaction_end_frame"]
    role = shot.get("end_pose_role", "reaction")
    if role not in {"reaction", "released_prop", "match_cut"}:
        raise ValueError("H3末态参考用途无效。")
    expected = selection["image"]["sha256"]
    if _sha(selected) != expected:
        raise ValueError("相邻镜已确认的末态参考与登记图像哈希不一致。")
    folder = dest / "end-pose"
    folder.mkdir(exist_ok=True)
    ref, end, meta, transform = _snapshot_reference(
        api, shot, folder, selected, {"seed": receipt["seed"]}, progress
    )
    if meta["sha256"] != expected:
        raise ValueError("确认的末态参考在准备过程中发生改变。")
    if mirrored:
        end = _mirror_image(end, folder / "model-end.png")
        transform += "; hflip for model coordinates"

    def thumbnail(path):
        with Image.open(path) as image:
            return np.asarray(image.convert("RGB").resize((120, 160), Image.Resampling.BOX), dtype=float)

    a, b = thumbnail(first), thumbnail(end)
    y, x = np.mgrid[:160, :120]
    borders = (x < 20) | (x >= 100) | (y >= 128)
    bg = float(np.abs(a[borders] - b[borders]).mean())
    lower = float(np.abs(a[80:] - b[80:]).mean())
    corr = (
        float(np.corrcoef(a[borders].ravel(), b[borders].ravel())[0, 1])
        if min(a[borders].std(), b[borders].std()) > 0
        else 0.0
    )
    data = {
        "selection": selection,
        "role": role,
        "original_sha256": expected,
        "original_file": str(ref.relative_to(dest)),
        "adapted_file": str(end.relative_to(dest)),
        "adapted_sha256": _sha(end),
        "transform": transform,
        "background_correlation": round(corr, 4),
        "background_mae": round(bg, 3),
        "lower_frame_mae": round(lower, 3),
    }
    receipt["reaction_end_reference"] = data
    from .prop_match import COLOR_NAMES, HUES, _colors, _object

    prop_text = str(shot.get("references", {}).get("prop", "")).lower()
    color = next((v for k, v in COLOR_NAMES.items() if k in prop_text), None)
    color = color or next((v for v in HUES if v in prop_text), None)
    object_match = True
    if color and re.search(r"杯|\b(?:cup|mug)\b", prop_text + " " + shot.get("confirmed_shot", ""), re.I):
        boxes = []
        soft_masks = []
        for image in (a, b):
            strong, soft = _colors(image.astype(np.uint8), color)
            obj = _object(strong)
            boxes.append(obj[1] if obj else None)
            soft_obj = _object(soft)
            soft_masks.append(soft_obj[0] if soft_obj else None)
        object_match = False
        match = {"color": color, "boxes_xyxy": boxes, "measurement_size": [120, 160]}
        if all(boxes):
            (l, t, r, bot), other = boxes
            box_change = max(abs(i - j) for i, j in zip(boxes[0], other))
            extent = max(r - l, bot - t)
            margin = max(6, round(0.72 * extent))
            local = (
                slice(max(0, t - margin // 2), min(160, bot + margin // 2)),
                slice(max(0, l - margin), min(120, r + margin)),
            )
            hand_prop_mae = float(np.abs(a[local] - b[local]).mean())
            object_match = box_change <= max(3, 0.13 * extent) and hand_prop_mae <= 20
            match.update(max_edge_shift=box_change, hand_and_object_mae=round(hand_prop_mae, 3))
            if not object_match and all(mask is not None for mask in soft_masks):
                # An unchanged handle can fall below the strong saturation threshold
                # at one exposure. Test agreement of its whole relaxed silhouette.
                old, new = soft_masks
                overlap = float(np.count_nonzero(old & new) / np.count_nonzero(old | new))
                centers = [np.argwhere(mask).mean(axis=0) for mask in soft_masks]
                shift = float(np.linalg.norm(centers[0] - centers[1]))
                object_match = overlap >= .85 and shift <= max(1.5, .05 * extent) and hand_prop_mae <= 12
                match.update(soft_mask_iou=round(overlap, 4), centroid_shift=round(shift, 3))
        data["object_alignment"] = match
    if role == "match_cut":
        # A changing window or light can invert entire regions while the
        # outline of the subject and the camera geometry stay aligned.
        from scipy.ndimage import gaussian_filter
        def edges(rgb):
            gy, gx = np.gradient(gaussian_filter(rgb.mean(axis=2), 1.0))
            return gaussian_filter(np.minimum(np.hypot(gy, gx), 30), 1.4)
        ea, eb = edges(a), edges(b)
        edge_corr = float(np.corrcoef(ea.ravel(), eb.ravel())[0, 1]) if min(ea.std(), eb.std()) > 0 else 0.0
        border_corr = (float(np.corrcoef(ea[borders], eb[borders])[0, 1])
                       if min(ea[borders].std(), eb[borders].std()) > 0 else 0.0)
        data.update(edge_correlation=round(edge_corr, 4), border_edge_correlation=round(border_corr, 4))
        if min(edge_corr, border_corr) < .45 or not object_match:
            data.update(applied=False, reason="相邻参考图的构图或道具位置发生了变化。")
            return
    elif corr < 0.88 or bg > 19 or lower > 18 or not object_match:
        data.update(applied=False, reason="首尾参考的背景和下半画面构图不够一致。")
        return
    endpoint = _upload_image(api, end)
    lifted = None
    timing = receipt.get("timing_guide")
    if timing and timing.get("mode") == "continuous_h3_v2v":
        timing = None
    if role == "released_prop" and prior_take and not timing:
        from .retake import cup_travel

        stream = probe_video(prior_take)
        lo, hi = shot.get("retake_range") or (0, int(stream["nb_frames"]))
        measurement = cup_travel(
            prior_take,
            lo,
            hi,
            float(Fraction(stream["avg_frame_rate"])),
            shot.get("references", {}).get("prop", ""),
        )
        if measurement:
            index = measurement["peak_lift_frame"]
            key = folder / "prior-lift.png"
            _extract_frame(prior_take, lo + index, key)
            if mirrored:
                key = _mirror_image(key, folder / "model-prior-lift.png")
            lifted = _upload_image(api, key)
            lifted["frame"] = min(
                round(0.77 * visible), max(round(0.30 * visible), round(index * visible / (hi - lo)))
            )
            data["lifted_pose"] = {
                **lifted,
                "source_sha256": _sha(prior_take),
                "source_frame": lo + index,
                "file": str(key.relative_to(dest)),
                "measurement": measurement,
            }
    last_guide_frame = 0
    if timing:
        if role != "released_prop":
            data.update(applied=False, reason="转头末态不适用于接触前停顿的重拍。")
            return
        anchors = timing["native_h3_anchors"]
        if anchors[-1]["role"] == "original_end_pose":
            # Only remove the old ending after the approved replacement has passed
            # the scene and prop checks above. Preserve the live pause and lift.
            old_control = graph.pop(graph["9"]["inputs"]["conditioning"][0])
            graph.pop(old_control["inputs"]["image"][0])
            graph["9"]["inputs"]["conditioning"] = old_control["inputs"]["positive"]
            timing["replaced_end_anchor"] = anchors.pop()
        last_guide_frame = max(item["frame"] + item["length"] - 1 for item in anchors)
    reaction_cue = None
    if role == "reaction":
        bells = [cue["at_seconds"] for cue in shot.get("sound_cues", []) if cue["kind"] == "bell"]
        if len(bells) == 1:
            reaction_cue = float(bells[0])
    times = h3.condition_settled_pose(graph, endpoint["load_image"], visible, role, lifted, last_guide_frame,
                                      reaction_cue=reaction_cue)
    data["visible_end_anchor_used"] = len(times) > 1
    if len(times) == 1:
        data["visible_end_anchor_note"] = "此前的时序约束占用可见镜尾；只绑定原生末帧。"
    if role == "reaction":
        graph["8"]["inputs"]["prompt"] += (
            " Begin in the exact gaze of the opening frame. At the sound cue, lift the eyes "
            "and turn once, directly into the gaze shown in the ending reference. Keep both hands resting "
            "where they started and the tabletop object still throughout. Settle into the indicated gaze and hold."
        )
        if reaction_cue is not None:
            data["planned_cue_seconds"] = reaction_cue
            data["opening_hold_frame"] = graph.get("74", {}).get("inputs", {}).get("frame_idx", 0)
    elif role == "released_prop":
        graph["8"]["inputs"]["prompt"] += (
            " Complete the lift and set the single object down before the end. "
            "The holding fingers then open and move visibly away. Hold the released resting pose through the cut."
        )
    else:
        graph["8"]["inputs"]["prompt"] += (
            " Move naturally toward the next shot's opening pose and light. "
            "Settle into its head direction, body position and eye line at the end."
        )
    data.update(
        applied=True,
        binding=endpoint,
        anchors_at_native_frames=times,
        reason="同场景确认图保留了原背景、桌面布局和道具位置，绑定到实际H3末态条件。",
    )


def _h3_continuous_control(
    api, graph, shot, prior, dest, first, receipt, mirrored, frames, visible, progress
):
    from . import retake

    end = receipt.get("reaction_end_reference", {})
    ending = dest / end["adapted_file"] if end.get("applied") else None
    guide = dest / "h3-continuous-control.mp4"
    data = receipt.get("timing_guide")
    if not data or not guide.is_file() or _sha(guide) != data["sha256"]:
        progress("正在按首剪的真实手势安排停顿、提杯、下降及收手。")
        data = retake.continuous_h3(
            prior, guide, shot, first, ending, frames, visible, mirrored
        )
        info = probe_video(guide)
        if not info or int(info["nb_frames"]) != frames or Fraction(info["avg_frame_rate"]) != 24:
            raise RuntimeError("H3 连续参考的帧数或时间基与目标视频不一致。")
        data.update(
            _upload_image(api, guide),
            file=guide.name,
            stream=info,
            source_sha256=_sha(prior),
            opening_sha256=_sha(first),
            end_sha256=end["adapted_sha256"] if ending is not None else None,
            video_latent_time=((frames - 5) // 17) * 5 + 2,
            audio_latent_time=round(frames / 24 * 40),
            denoise=0.08,
            estimated_initial_sigma=round(12 * 0.08 / (1 + 11 * 0.08), 5),
        )
        receipt["timing_guide"] = data
    h3.condition_continuous(graph, data["load_image"], data["denoise"])
    if ending is not None:
        end.update(
            anchors_at_native_frames=[frames - 1],
            visible_end_anchor_used=False,
            ending_control="连续控制图在交付镜尾平滑收束到确认图，另绑定原生最终帧。",
        )


def _directed_h3_controls(
    api, graph, shot, prior, dest, first, receipt, mirrored, frames, visible, end, progress
):
    from .retake import MotionGuideUnavailable

    # A measured pickup and return in the approved take supplies a continuous
    # trajectory, even when no matching, independently confirmed end image exists.
    # Resuming a submitted sparse job must preserve its original workflow.
    if (shot.get("selected_frame") and (not end or shot.get("end_pose_role") == "released_prop")
            and not receipt.get("timing_guide", {}).get("native_h3_anchors")):
        if end and shot.get("end_pose_role") == "released_prop":
            _settled_pose(api, graph, shot, end, dest, first, receipt, mirrored, progress, visible, None)
            if not receipt["reaction_end_reference"]["applied"]:
                end = None
        try:
            _h3_continuous_control(
                api, graph, shot, prior, dest, first, receipt, mirrored, frames, visible, progress
            )
            return
        except MotionGuideUnavailable as exc:
            receipt["continuous_guide_fallback"] = str(exc)
    _h3_retake_control(api, graph, prior, dest, shot, receipt, mirrored, progress, frames)
    if end:
        _settled_pose(api, graph, shot, end, dest, first, receipt, mirrored, progress, visible, prior)


def _render(shot, project_dir, reference, progress, lock, reference_only, previous_video=None,
            reuse_first_beat_from=None, retake_source=None, reaction_end_reference=None):
    dest = Path(project_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    source = Path(reference).resolve() if reference else None
    # The application assigns one immutable output directory per production attempt.
    signature = {"shot": shot, "upload_sha256": _sha(source) if source else None}
    end_reference=Path(reaction_end_reference).resolve() if reaction_end_reference else None
    if end_reference:
        signature["reaction_end_sha256"]=_sha(end_reference)
        if signature["reaction_end_sha256"]!=shot.get("reaction_end_frame",{}).get("image",{}).get("sha256"):
            raise ValueError("末态参考必须绑定已确认的具体版本。")
    prior_take = Path(retake_source).resolve() if retake_source else None
    timed_retake = False
    if prior_take:
        from . import retake
        signature["retake_source_sha256"] = _sha(prior_take)
        timed_retake = retake.before_contact_pause(shot.get("retake_instruction", ""))
    donor = Path(reuse_first_beat_from).resolve() if reuse_first_beat_from else None
    if donor:
        signature.update(reuse_first_beat_from=str(donor), reuse_receipt_sha256=_sha(donor / "receipt.json"))
    previous = Path(previous_video).resolve() if previous_video else None
    if previous:
        signature["previous_sha256"] = _sha(previous)
    mutex = lock if lock is not None else GPU_LOCK
    progress("正在等待本机视频生成资源。")
    if not mutex.acquire(timeout=1800):
        raise TimeoutError("等待本机视频生成资源超时。")
    api = None
    receipt_path = dest / "receipt.json"
    receipt = None
    try:
        if receipt_path.exists():
            existing = json.loads(receipt_path.read_text(encoding="utf-8"))
            # Pre-routing jobs ran Wan and recorded no model field in the shot.
            if ("video_backend" not in existing and shot.get("video_model") == "wan"
                    and "video_model" not in existing["request"]["shot"]):
                signature["shot"] = {key: value for key, value in shot.items() if key != "video_model"}
            if existing["request"] != signature:
                raise ValueError("已有制作目录绑定了不同的镜头或素材版本。")
            receipt = existing
        else:
            seed = int(shot["seed"]) if shot.get("seed") is not None else int.from_bytes(os.urandom(4), "big")
            backend = _video_backend(shot, prior_take or donor)
            if donor and backend == "h3":
                raise ValueError("H3 单首帧方案不能续用 Wan 的第一段动作，请整镜重拍或选择 Wan。")
            receipt = {"request": signature, "seed": seed, "created_at": time.time(),
                       "video_backend": backend, "motion_scope": "shot_only"}
            write_json(receipt_path, receipt)
        if receipt.get("state") == "completed":
            outputs = {role: dest / receipt[role]["file"] for role in ("reference", "first_frame", "video")}
            if receipt.get("model_first_frame"):
                outputs["model_first_frame"] = dest / receipt["model_first_frame"]["file"]
            if all(path.is_file() and _sha(path) == receipt[role]["sha256"] for role, path in outputs.items()):
                return {**{role: path.name for role, path in outputs.items()}, "receipt": receipt_path.name}
        if "motion_scope" not in receipt:
            # A pending pre-upgrade request must still reconstruct its exact graph.
            shot = dict(shot, _legacy_motion=True)
        use_h3 = receipt.get("video_backend", "wan") == "h3"
        # A supplied single-shot opening can be prepared without loading Wan.
        if not use_h3 or (not prior_take and ((_sequence(shot) and not shot.get("selected_frame")) or source is None)):
            progress("正在检查本机 Wan 服务与权重。")
            api, receipt["runtime"] = _start_service()
        progress("正在准备你提供的参考图。" if source else "正在根据镜头描述生成参考图。")
        if prior_take and not shot.get("selected_frame"):
            # A directed revision inherits the image shown at the original cut-in.
            first = (shot.get("retake_range") or [0])[0]
            frame = dest / "retake-opening.png"
            _extract_frame(prior_take, first, frame)
            ref = frame
            ref_meta = {"file": frame.name, "sha256": _sha(frame), "source": "adopted_source_cut_in"}
            transform = "沿用所选版本的镜头入点"
            receipt["continuity"] = {"prepared": True, "source_frame": first,
                                     "source_sha256": signature["retake_source_sha256"]}
        elif donor:
            ref, frame, ref_meta, transform = _adopt_first_beat(donor, dest, shot, receipt)
        elif _sequence(shot) and not shot.get("selected_frame"):
            ref, frame, ref_meta, transform = _sequence_frame(api, shot, dest, source, previous, receipt, progress)
        else:
            ref, frame, ref_meta, transform = _snapshot_reference(api, shot, dest, source, receipt, progress)
        if shot.get("selected_frame"):
            selection = shot["selected_frame"]
            if ref_meta["sha256"] != selection["image"]["sha256"]:
                raise ValueError("拍动采用的原图与指定的项目首帧版本不一致。")
            with Image.open(ref) as original, Image.open(frame) as actual:
                receipt["selected_frame"] = {**selection, "original_size": list(original.size),
                                             "input_size": list(actual.size), "transform": transform,
                                             "actual_file": frame.name, "actual_sha256": _sha(frame)}
            ref_meta["source"] = "selected_project_frame"
        receipt.update(reference=ref_meta, first_frame={"file": frame.name, "sha256": _sha(frame),
                       "source_sha256": ref_meta["sha256"], "transform": transform}, state="first_frame_ready")
        write_json(receipt_path, receipt)
        result = {"reference": ref.name, "first_frame": frame.name, "receipt": receipt_path.name}
        mirrored = shot.get("mirror_handedness", False)
        if mirrored:
            frame = _mirror_image(frame, dest / "model-opening.png")
            receipt["model_first_frame"] = {"file": frame.name, "sha256": _sha(frame),
                                            "source_sha256": receipt["first_frame"]["sha256"], "transform": "hflip"}
            result["model_first_frame"] = frame.name
            if receipt.get("selected_frame"):
                selected=receipt["selected_frame"]
                selected.update(actual_file=frame.name, actual_sha256=_sha(frame),
                                transform=selected["transform"]+"; hflip for model coordinates")
            write_json(receipt_path, receipt)
        if reference_only:
            return result
        from . import performance_timing
        linked_opening = (shot.get("selected_frame") or {}).get("handoff")
        timed_pose = performance_timing.timing(shot) if use_h3 and not timed_retake and not linked_opening else None
        response_frame = None
        if use_h3:
            if api:
                _release_models(api)
                receipt["reference_runtime"] = receipt["runtime"]
            if timed_pose:
                progress("正在按指定的停顿时长准备动作后的表情参考。")
                old_pose = receipt.get("performance_opening")
                if old_pose:
                    prepared = dest / old_pose["input_file"]
                    if _sha(prepared) != old_pose["request"]["opening_sha256"]:
                        raise ValueError("表演开场的原始准备图已改变。")
                    frame = prepared
                if (dest/"video-job.json").exists() and not old_pose:
                    # An existing submission must resume its original conditioning.
                    response_frame = performance_timing.response_image(frame,timed_pose,dest,progress,
                                                                      prior_take=None if mirrored else prior_take)
                else:
                    frame,response_frame,pose = performance_timing.expression_inputs(
                        frame,timed_pose,dest,progress,prior_take=None if mirrored else prior_take,
                        submitted=(dest/"video-job.json").exists())
                    if pose:
                        receipt["performance_opening"] = pose
                        condition = {"file":frame.name,"sha256":pose["opening_sha256"],
                                     "source_sha256":ref_meta["sha256"],"transform":pose["method"]}
                        if mirrored:
                            receipt["model_first_frame"] = condition
                            result["model_first_frame"] = frame.name
                        else:
                            receipt["first_frame"] = condition
                            result["first_frame"] = frame.name
                        if receipt.get("selected_frame"):
                            receipt["selected_frame"].update(actual_file=frame.name,actual_sha256=pose["opening_sha256"],
                                                             transform=pose["method"])
                        write_json(receipt_path,receipt)
            progress("正在准备本机 MiniMax H3 单首帧视频服务。")
            api, receipt["runtime"] = h3.start_service()
        progress("首帧已保存，正在用该图生成镜头。")
        # Preserve the returned upload name across resume; ComfyUI must read exactly these bytes.
        binding = receipt.get("video_input")
        if binding is None or binding["sha256"] != _sha(frame):
            binding = _upload_image(api, frame)
            receipt["video_input"] = binding
        video = dest / "shot.mp4"
        model_video = dest / "model-shot.mp4" if mirrored else video
        beats = shot.get("motion_beats")
        if use_h3:
            sequence = _sequence(shot)
            target_frames, target_fps = _source_format(shot)
            # H3's 24 fps VAE accepts 17k+5 frames. Give the sequence editor
            # enough original picture time for its in/out handles without retiming.
            frames = 5 + 17 * math.ceil((math.ceil(target_frames * 24 / target_fps) - 5) / 17) if sequence else _single_h3_frames(shot)
            motion = _motion_text(shot)
            selection = shot.get("selected_frame") or {}
            if selection.get("cut_frame") and selection.get("camera_continuation") and not receipt.get("performance_opening"):
                motion += " " + selection["camera_continuation"]
            hold = sequence and not timed_retake and _held_wait(shot)
            if hold:
                motion += (" The person remains seated in the starting pose through the entire shot. "
                           "Only subtle breathing and blinking. Keep the hands resting and the visible "
                           "surroundings in their opening positions until the cut. Fixed camera.")
            if timed_retake and re.search(r"手|\bhand\b", shot.get("retake_instruction",""), re.I):
                motion += (" The reaching hand briefly hovers before contact with a visible gap. "
                           "The gaze and breathing continue naturally, then the same hand completes the action.")
            graph = h3.graph(_mirror_directions(motion) if mirrored else motion, binding["load_image"],
                             receipt["seed"], *_dimensions(shot), frames)
            visible=min(frames,round(float(shot.get("duration_seconds",frames/24))*24))
            if timed_retake:
                _directed_h3_controls(api,graph,shot,prior_take,dest,frame,receipt,mirrored,frames,visible,end_reference,progress)
            elif timed_pose:
                response_binding = _upload_image(api, response_frame) if response_frame is not None else None
                pose=receipt.get("performance_opening") or {}
                if pose.get("mode")=="neutral_hold_and_closed_smile_v2":
                    guide=dest/"performance-control.mp4"
                    control=receipt.get("performance_control")
                    if not control or not guide.is_file() or _sha(guide)!=control["guide_sha256"]:
                        progress("正在从同一人物的开场和微笑准备连续表演参考。")
                        control=performance_timing.continuous_smile(frame,response_frame,pose,
                                None if mirrored else prior_take,guide,frames,timed_pose)
                        info=probe_video(guide)
                        if not info or int(info["nb_frames"])!=frames or Fraction(info["avg_frame_rate"])!=24:
                            raise ValueError("连续表演参考的帧数或原生时间基不符。")
                        control.update(_upload_image(api,guide),stream=info)
                        receipt["performance_control"]=control
                    h3.condition_continuous(graph,control["load_image"],control["denoise"])
                receipt["performance_timing"] = performance_timing.apply(graph, timed_pose, response_binding)
                if receipt.get("performance_control"):
                    receipt["performance_timing"].update(guide="native_H3_continuous_video_and_endpoints",
                                                        guide_sha256=receipt["performance_control"]["guide_sha256"])
            elif end_reference:
                _settled_pose(api,graph,shot,end_reference,dest,frame,receipt,mirrored,progress,visible,prior_take)
            if hold and not end_reference and not timed_pose:
                cue_frames=h3.condition_wait(graph, min(frames, round(float(shot["duration_seconds"])*24)))
                receipt["pose_hold"]={"source_sha256":binding["sha256"],"anchors_at_native_frames":cue_frames,
                                      "fps":24,"reason":"confirmed locked-off waiting beat"}
            receipt.update(state="video_pending", video_job="video-job.json")
            write_json(receipt_path, receipt)
            output = _job(api, graph, dest, "video", 1800, progress, output_node="16")
            native = dest / "h3-native.mp4" if sequence else model_video
            save_video(api, output, native)
            info = probe_video(native)
            if not info or (info["width"], info["height"], int(info["nb_frames"]), Fraction(info["avg_frame_rate"])) != (*_dimensions(shot), frames, 24):
                raise RuntimeError("H3 实际输出画幅、帧数或帧率与已提交工作流不同。")
            provenance = {"job": "video-job.json", "workflow": "video-workflow.json", "model": "MiniMax H3"}
            if timed_retake:
                provenance["guide_sha256"] = receipt["timing_guide"]["sha256"]
            elif receipt.get("performance_control"):
                provenance["guide_sha256"] = receipt["performance_control"]["guide_sha256"]
            if sequence:
                converted = h3_timeline_source(native, model_video, target_fps)
                provenance.update(native_file=native.name, native_sha256=_sha(native), native_stream=info,
                                  timeline_conversion=f"full native duration, original speed, {target_fps} fps",
                                  timeline_frame_count=int(converted["nb_frames"]))
        elif timed_retake:
            graph = _graph(shot, "video", receipt["seed"])
            graph["56"]["inputs"]["image"] = binding["load_image"]
            frames, fps = _source_format(shot)
            guide = dest / "retake-timing-guide.mp4"
            guide_data = receipt.get("timing_guide")
            if not guide_data or not guide.is_file() or _sha(guide) != guide_data["sha256"]:
                progress("正在按旧版动作定位接触前的手位，为重新拍摄准备时序参考。")
                guide_data = retake.prepare_guide(prior_take, guide, shot, frames, fps, mirrored)
                guide_data.update(_upload_image(api, guide), file=guide.name,
                                  source_sha256=signature["retake_source_sha256"])
                receipt["timing_guide"] = guide_data
            retake.condition_workflow(graph, guide_data["load_image"], frames)
            receipt.update(state="video_pending", video_job="video-job.json")
            write_json(receipt_path, receipt)
            progress("正在重新生成这一镜的停顿、接触及后续动作。")
            output = _job(api, graph, dest, "video", 1200, progress)
            save_video(api, output, model_video)
            provenance = {"job": "video-job.json", "workflow": "video-workflow.json",
                          "guide_sha256": guide_data["sha256"]}
        elif _sequence(shot) and isinstance(beats, list) and len(beats) == 2 and all(
                isinstance(beat, str) and beat.strip() for beat in beats):
            provenance = _render_beats(api, shot, dest, receipt, progress)
        else:
            graph = _graph(shot, "video", receipt["seed"])
            graph["56"]["inputs"]["image"] = binding["load_image"]
            receipt.update(state="video_pending", video_job="video-job.json")
            write_json(receipt_path, receipt)
            output = _job(api, graph, dest, "video", 1200, progress)
            save_video(api, output, model_video)
            provenance = {"job": "video-job.json", "workflow": "video-workflow.json"}
        if mirrored:
            _restore_display_video(model_video, video)
            provenance.update(model_file=model_video.name, model_sha256=_sha(model_video), transform="hflip")
        stream = probe_video(video)
        frames, fps = _source_format(shot)
        if use_h3 and not _sequence(shot):
            frames, fps = _single_h3_frames(shot), 24
        elif use_h3:
            frames = provenance["timeline_frame_count"]
        if stream and (stream["width"], stream["height"], int(stream["nb_frames"])) != (*_dimensions(shot), frames):
            raise RuntimeError("本机返回的视频规格与工作流不符。")
        if _sequence(shot):
            receipt["source_format"] = {"frames": frames, "fps": fps, "duration_seconds": frames / fps}
        receipt.update(state="completed", video={"file": video.name, "sha256": _sha(video), "stream": stream,
                       **provenance}, finished_at=time.time())
        receipt.pop("error", None)
        write_json(receipt_path, receipt)
        return dict(result, video=video.name)
    except Exception as exc:
        if receipt is not None:
            receipt["error"] = str(exc)
            write_json(receipt_path, receipt)
        raise
    finally:
        _release_models(api)
        mutex.release()


def render(shot, project_dir, reference=None, progress=lambda message: None, *, lock=None, previous_video=None,
           reuse_first_beat_from=None, retake_source=None, reaction_end_reference=None):
    """Return project-relative reference, actual first frame, video and provenance paths."""
    return _render(shot, project_dir, reference, progress, lock, False, previous_video, reuse_first_beat_from,
                   retake_source, reaction_end_reference)


def prepare_reference(shot, project_dir, reference=None, progress=lambda message: None, *, lock=None,
                      previous_video=None):
    """Run only the reference stage; a later render in the same directory reuses its job."""
    return _render(shot, project_dir, reference, progress, lock, True, previous_video)
