"""Edit the explicitly adopted project image with the local MiniMax H3-Image model."""

import json
import math
import os
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image

from benchmark.step2.run import observe, snapshot, write_json

from . import compat07, edit_guides, h3, media
from .paths import CACHE_ROOT, h3_python

PORT = int(os.environ.get("VIDEOENGINE_H3_IMAGE_PORT", 8232))
CACHE = CACHE_ROOT / "h3-image"
SERVICE = Path(os.environ.get("VIDEOENGINE_H3_IMAGE_SERVICE", CACHE_ROOT / "workbench/h3-image"))
PRESET = Path(__file__).resolve().parents[1] / "benchmark/first-frame-models/h3-image"
MODEL = "MiniMax-H3-Image"


def _weights():
    new = json.loads((PRESET / "models.json").read_text("utf-8"))
    files = [(CACHE / "models" / w["folder"] / w["name"], w["bytes"], w) for w in new]
    for w in h3._read("models.json"):
        if w["folder"] in ("text_encoders", "clip_projections"):
            files.append((h3.DEPLOYMENT / "models" / w["folder"] / w["name"], w["size"], w))
    return files


def installed():
    try:
        return (
            all(p.stat().st_size == size for p, size, _ in _weights())
            and h3_python(h3.DEPLOYMENT).is_file()
        )
    except OSError:
        return False


def _start():
    weights = {}
    for p, size, spec in _weights():
        if not p.is_file() or p.stat().st_size != size:
            raise RuntimeError(f"本地图片编辑模型尚未就绪：{p.name}")
        sha = h3._digest(p, size, p.stat().st_mtime_ns)
        if sha != spec["sha256"]:
            raise RuntimeError(f"图片编辑权重校验失败：{p.name}")
        weights[p.name] = {"bytes": size, "sha256": sha, "revision": spec["revision"], "repo": spec["repo"]}
    shared = h3.DEPLOYMENT / "models"
    paths = {
        "h3_image_shared": {
            "custom_nodes": str(h3.DEPLOYMENT / "service/custom_nodes"),
            "text_encoders": str(shared / "text_encoders"),
            "clip_projections": str(shared / "clip_projections"),
        }
    }
    api, system = h3.connect_runtime(PORT, SERVICE, CACHE / "models", paths, ["ComfyUI-ClipProj"])
    return api, {
        "model": MODEL,
        "engine": "ComfyUI",
        "endpoint": api.base,
        "comfyui_version": system["comfyui_version"],
        "torch_version": system["pytorch_version"],
        "argv": system["argv"],
        "weights": weights,
    }


def _canvas(size, pixels):
    # Use whole 32-pixel grid units at the input's aspect ratio wherever possible.
    w, h = size
    divisor = math.gcd(w, h)
    a, b = w // divisor, h // divisor
    multiplier = round(math.sqrt(pixels / (a * b)) / 32)
    if multiplier >= 1:
        return 32 * multiplier * a, 32 * multiplier * b
    scale = math.sqrt(pixels / (w * h))
    return max(32, round(w * scale / 32) * 32), max(32, round(h * scale / 32) * 32)


def edit_graph(image, prompt, seed, width, height):
    # Native image_minimax_h3_image_edit template, with the proven 4B projected
    # vision encoder, one selected image, no optional prompt enhancer and tiled decode.
    return {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": "minimax_h3_image_pruned_w4a8.safetensors", "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "qwen3vl_4b_int8_convrot.safetensors",
                "type": "krea2",
                "device": compat07.clip_device(),
            },
        },
        "3": {
            "class_type": "ClipProjApply",
            "inputs": {"clip": ["2", 0], "projection": "mmh3-4b-ClipProj-v3-mlp.safetensors"},
        },
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_image_vae_fp16.safetensors"}},
        "5": {"class_type": "LoadImage", "inputs": {"image": image}},
        "6": {
            "class_type": "MiniMaxH3ImageConditioning",
            "inputs": {
                "clip": ["3", 0],
                "vae": ["4", 0],
                "prompt": prompt,
                "width": width,
                "height": height,
                "images.image_1": ["5", 0],
            },
        },
        "7": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["6", 0]}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["6", 1],
                "seed": seed,
                "steps": 6,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "9": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["8", 0],
                "vae": ["4", 0],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            },
        },
        "58": {
            "class_type": "SaveImage",
            "inputs": {"images": ["9", 0], "filename_prefix": "workbench/first-frame-edit"},
        },
    }


def _save_result(api, descriptor, path):
    tmp = path.with_suffix(".part")
    with api.open("/view?" + urlencode(descriptor), timeout=180) as source, tmp.open("wb") as out:
        shutil.copyfileobj(source, out)
    with Image.open(tmp) as image:
        if image.format != "PNG":
            raise ValueError("图片编辑服务没有返回 PNG。")
        image.load()
        size = image.size
    tmp.replace(path)
    return size


def _expand_instruction(source, source_digest, instruction):
    """Pass the latest edit verbatim, using source metadata only for geometric guides."""
    context = ""
    origin = source.parent / "receipt.json"
    if origin.is_file():
        parent = json.loads(origin.read_text("utf-8"))
        if source_digest in (parent.get("sha256"), parent.get("output_sha256")):
            context = parent.get("instruction", "") if parent.get("model") == MODEL else parent.get("prompt", "")
    guidance = []
    if re.search(r"(拉远|后退|拉开|退后|pull back|zoom out)", instruction, re.IGNORECASE):
        guidance.append(
            "Move the camera back. The subject occupies a visibly smaller fraction of the unchanged canvas. "
            "Reveal a wider continuous area of the same surroundings beyond the input framing."
        )
        if re.search(r"中景|medium shot", instruction, re.IGNORECASE):
            guidance.append(
                "Compose a head-to-waist medium shot with clearly more setting around the subject."
            )
    if re.search(
        r"自己的[左右]手|自身[左右]手|her own (left|right) hand|his own (left|right) hand",
        instruction,
        re.IGNORECASE,
    ):
        left = bool(re.search(r"自己的左手|自身左手|own left hand", instruction, re.IGNORECASE))
        side, screen = ("left", "right") if left else ("right", "left")
        guidance.append(
            f"The person's anatomical {side} hand determines the direction. For a person facing the camera, "
            f"that hand is on the viewer's {screen}."
        )
    if re.search(r"杯柄|把手|handle", instruction, re.IGNORECASE) and re.search(
        r"转向|转到|旋转|turn|rotate", instruction, re.IGNORECASE
    ):
        guidance.append(
            "Turn the single existing object's handle to the requested side. Keep only one handle, "
            "still attached to that same object. The hands stay in their original positions."
        )
    if re.search(r"空隙|间隙|不碰|不接触|留.*间距|gap", instruction, re.IGNORECASE):
        guidance.append(
            "Leave a clearly visible strip of empty space between the indicated fingertips and object. "
            "The two silhouettes stay visibly separate."
        )
    # The selected pixels already describe the old scene.  Feeding the previous
    # edit's caption to Qwen caused its old operation to replace this one.
    prompt = "Edit <Picture 1>. " + instruction.strip()
    prompt += "\nKeep the same subject, clothes, objects and setting except for changes requested above."
    if guidance:
        prompt += "\n" + " ".join(guidance)
    return prompt, {
        "method": "current_instruction_with_bound_pixels",
        "bound_source_sha256": source_digest,
        "source_description": context,
        "current_instruction": instruction.strip(),
        "spatial_terms": guidance,
    }


def edit(reference: Path, instruction: str, output_dir: Path, progress=lambda message: None, *, head_pose=None) -> Path:
    dest = Path(output_dir).resolve()
    source = Path(reference).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        source_size = image.size
    digest = media._sha(source)
    path = dest / "edited.png"
    report_file = dest / "receipt.json"
    if report_file.is_file():
        receipt = json.loads(report_file.read_text("utf-8"))
        if receipt["source_sha256"] != digest or receipt["instruction"] != instruction:
            raise ValueError("该图片候选已绑定另一条指令或不同的参考图。")
        if (
            receipt.get("state") == "completed"
            and path.is_file()
            and media._sha(path) == receipt["output_sha256"]
        ):
            return path
    else:
        receipt = {
            "model": MODEL,
            "source_file": str(source),
            "source_sha256": digest,
            "source_size": list(source_size),
            "instruction": instruction,
            "seed": int.from_bytes(os.urandom(4), "big"),
            "attempts": [],
            "state": "preparing",
            "created_at": time.time(),
        }
        write_json(report_file, receipt)
    if "prompt" not in receipt:
        progress("正在本地整理参考图中需要保留的内容和这次修改后的画面。")
        try:
            receipt["prompt"], receipt["prompt_expansion"] = _expand_instruction(
                source, digest, instruction
            )
        except Exception as exc:
            receipt.update(state="failed", error=f"本地编辑指令整理失败：{exc}")
            write_json(report_file, receipt)
            raise
        write_json(report_file, receipt)
    prompt = receipt["prompt"]
    with media.GPU_LOCK:
        api = None
        stop = threading.Event()
        monitor = None
        metrics = {"samples": 0, "peak_system_ram_used_mib": None, "gpu_observations": {}}
        try:
            progress("正在检查 MiniMax H3-Image 本地图片编辑权重。")
            api, receipt["runtime"] = _start()
            original = dest / ("input" + source.suffix.lower())
            if source != original and (not original.is_file() or media._sha(original) != digest):
                shutil.copyfile(source, original)
            if media._sha(original) != digest:
                raise ValueError("已采用首帧在取回时发生变化，请重新提交。")
            binding = receipt.get("binding") or media._upload_image(api, original)
            if binding["sha256"] != digest:
                raise ValueError("送入模型的首帧与所选版本不一致。")
            receipt.update(binding=binding, input_file=original.name, state="generating")

            def sample():
                while True:
                    observe(metrics, snapshot())
                    if stop.wait(2):
                        return

            monitor = threading.Thread(target=sample, daemon=True)
            monitor.start()
            for attempt, pixels in enumerate((4 * 1024**2, 1024**2), 1):
                folder = dest / f"attempt-{attempt}"
                folder.mkdir(exist_ok=True)
                width, height = _canvas(source_size, pixels)
                workflow = edit_graph(binding["load_image"], prompt, receipt["seed"], width, height)
                if len(receipt["attempts"]) < attempt:
                    receipt["attempts"].append(
                        {"folder": folder.name, "width": width, "height": height, "started_at": time.time()}
                    )
                record = receipt["attempts"][attempt - 1]
                # Keep already submitted jobs bound to their original graph during recovery.
                submitted = folder / "first-frame-workflow.json"
                if submitted.is_file():
                    workflow = json.loads(submitted.read_text("utf-8"))
                else:
                    context = receipt.get("prompt_expansion", {}).get("source_description", "")
                    guide = edit_guides.layout(original, instruction, width, height, context, head_pose=head_pose)
                    if guide is not None:
                        canvas, mask, note = guide
                        canvas.save(folder / "layout.png")
                        mask.save(folder / "mask.png")
                        guide_binding = media._upload_image(api, folder / "layout.png")
                        mask_binding = media._upload_image(api, folder / "mask.png")
                        edit_guides.condition(
                            workflow, guide_binding["load_image"], mask_binding["load_image"]
                        )
                        workflow["6"]["inputs"]["prompt"] += " " + note["prompt_suffix"]
                        record["spatial_guidance"] = {
                            **note,
                            "derived_from": digest,
                            "canvas": guide_binding,
                            "mask": mask_binding,
                            "native_reference": binding,
                        }
                write_json(report_file, receipt)
                try:
                    progress(f"正在按所选首帧与文字指令编辑图片（{width}×{height}）。")
                    output = media._job(api, workflow, folder, "first-frame", 3600, progress)
                except RuntimeError as exc:
                    record["error"] = str(exc)
                    memory_error = any(
                        term in str(exc).lower()
                        for term in (
                            "out of memory",
                            "outofmemory",
                            "not enough memory",
                            "allocation on device",
                            "显存不足",
                        )
                    )
                    if attempt == 1 and memory_error:
                        progress("本机无法完成首选分辨率，正在同一张参考图上降低输出尺寸。")
                        continue
                    raise
                size = _save_result(api, output, path)
                if size != (width, height):
                    raise ValueError(f"返回的图片尺寸 {size} 与请求不一致。")
                job = json.loads((folder / "first-frame-job.json").read_text("utf-8"))
                history = json.loads((folder / "first-frame-history.json").read_text("utf-8"))
                if history["prompt"][1] != job["prompt_id"] or history["prompt"][2] != workflow:
                    raise RuntimeError("本地图片编辑服务的执行历史与所选参考图工作流不符。")
                record.update(job_id=job["prompt_id"], completed_at=time.time(), output=output)
                receipt.pop("error", None)
                receipt.update(
                    state="completed",
                    verified_against_server_history=True,
                    width=width,
                    height=height,
                    output_file=path.name,
                    output_sha256=media._sha(path),
                    completed_at=time.time(),
                    submit_to_result_seconds=round(time.time() - job["created_at"], 2),
                )
                return path
        except Exception as exc:
            state = "awaiting_service_result" if isinstance(exc, TimeoutError) else "failed"
            receipt.update(state=state, error=str(exc))
            raise
        finally:
            stop.set()
            if monitor:
                monitor.join()
            receipt["resource_observations"] = metrics
            write_json(report_file, receipt)
            if api and receipt["state"] != "awaiting_service_result":
                try:
                    queue = api.read("/queue")
                    if not queue.get("queue_running") and not queue.get("queue_pending"):
                        api.read("/free", b'{"unload_models":true,"free_memory":true}')
                except (ValueError, RuntimeError, OSError):
                    pass
