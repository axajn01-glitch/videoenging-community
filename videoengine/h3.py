"""Offline MiniMax H3 single-frame video backend for the local workbench."""

import hashlib
import json
import math
import os
import re
import socket
import subprocess
import time
from functools import lru_cache
from pathlib import Path

from benchmark.step2.run import LocalComfy
from . import compat07
from .paths import CACHE_ROOT, h3_python

DEPLOYMENT = CACHE_ROOT / "h3-first-frame"
SERVICE = Path(os.environ.get("VIDEOENGINE_H3_SERVICE", CACHE_ROOT / "workbench/h3"))
PORT = int(os.environ.get("VIDEOENGINE_H3_PORT", 8211))
ENDPOINT = f"http://127.0.0.1:{PORT}"
PRESET = Path(__file__).resolve().parents[1] / "benchmark/h3-first-frame"
# Cache only handles launched by this workbench. Never infer ownership from a port or PID.
_started_services = {}
NODES = {
    "ComfyUI-ClipProj": "401478e0db0a045098ca3396d298062236ac761a7c0160e09b14ecb55554e3a8",
    "ComfyUI-Spectrum-MiniMax-H3": "e9b5b59a629f5d37c6a64ec5b7d8118ef973726154cc21b06679d37aaec1e073",
}


def _read(name):
    return json.loads((PRESET / name).read_text(encoding="utf-8"))


def installed():
    """Fast availability check; service startup verifies the complete weights and runtime."""
    runtime = DEPLOYMENT / "runtime"
    nodes = DEPLOYMENT / "service/custom_nodes"
    files = [
        h3_python(DEPLOYMENT),
        runtime / "ComfyUI/main.py",
        compat07.torch_marker(DEPLOYMENT),
        *(nodes / name / "__init__.py" for name in NODES),
    ]
    try:
        return all(path.is_file() for path in files) and all(
            (DEPLOYMENT / "models" / m["folder"] / m["name"]).stat().st_size == m["size"]
            for m in _read("models.json")
        )
    except OSError:
        return False


@lru_cache(maxsize=8)
def _digest(path, size, mtime_ns):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _assets():
    weights = {}
    for entry in _read("models.json"):
        name = entry["folder"] + "/" + entry["name"]
        file = DEPLOYMENT / "models" / name
        stat = file.stat()
        sha = _digest(file, stat.st_size, stat.st_mtime_ns)
        if sha != entry["sha256"] or stat.st_size != entry["size"]:
            raise ValueError(f"H3 本地权重校验失败：{name}")
        weights[name] = {"sha256": sha, "bytes": stat.st_size, "revision": entry["revision"]}
    nodes = {}
    for entry in _read("deployment.json")["node_repos"]:
        directory = DEPLOYMENT / "service/custom_nodes" / entry["name"]
        sources = list(directory.glob("*.py")) + list((directory / "comfyui_spectrum_h3").rglob("*.py"))
        tree = hashlib.sha256()
        for src in sorted(sources, key=lambda f: f.relative_to(directory).as_posix()):
            tree.update(
                src.relative_to(directory).as_posix().encode()
                + b"\0"
                + hashlib.sha256(src.read_bytes()).digest()
            )
        if tree.hexdigest() != NODES[entry["name"]]:
            raise ValueError(f"H3 自定义节点代码与实测版本不符：{entry['name']}")
        nodes[entry["name"]] = {
            "commit": entry["commit"],
            "version": entry["version"],
            "code_sha256": tree.hexdigest(),
        }
    return weights, nodes


def _workflow():
    # Keep the service's node validation and the submitted graph identical.
    flow = _read("workflow.json")
    if compat07.enabled():
        flow["2"]["inputs"]["device"] = compat07.clip_device()
        flow["5"]["inputs"]["attention"] = compat07.attention()
    return flow


def graph(prompt, image, seed, width, height, frames):
    """Build a new silent, 24-fps first-frame graph. image is the Comfy upload name."""
    if not isinstance(prompt, str) or not prompt.strip() or not isinstance(image, str) or not image:
        raise ValueError("H3 需要实际上传的首帧和动作要求。")
    if min(width, height) < 32 or width % 32 or height % 32:
        raise ValueError("H3 的画幅边长必须为 32 的正整数倍。")
    if frames < 5 or frames > 3600 or (frames - 5) % 17:
        raise ValueError("H3 源片需要在 5 到 3600 之间使用 17k + 5 帧。")
    flow = _workflow()
    flow["8"]["inputs"].update(prompt=prompt, width=width, height=height, length=frames)
    flow["12"]["inputs"]["noise_seed"] = seed
    flow["16"]["inputs"]["filename_prefix"] = "workbench/h3"
    flow["17"]["inputs"]["image"] = image
    return flow


def condition_retake(flow, uploaded, anchors):
    """Add native H3 temporal constraints before the single real diffusion pass."""
    flow["40"] = {"class_type": "LoadVideo", "inputs": {"file": uploaded}}
    flow["41"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["40", 0]}}
    positive = ["8", 0]
    for index, anchor in enumerate(anchors):
        first, count = anchor["frame"], anchor["length"]
        image, control = str(42 + 2 * index), str(43 + 2 * index)
        flow[image] = {
            "class_type": "ImageFromBatch",
            "inputs": {"image": ["41", 0], "batch_index": anchor.get("guide_frame", first), "length": count},
        }
        flow[control] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": positive,
                "vae": ["4", 0],
                "latent": ["8", 1],
                "image": [image, 0],
                "frame_idx": first,
            },
        }
        positive = [control, 0]
    flow["9"]["inputs"]["conditioning"] = positive


def condition_wait(flow, visible_frames):
    """Anchor the same approved image on a locked-off hold; intervening time is sampled."""
    times = sorted({visible_frames // 2, visible_frames - 1} - {0})
    positive = ["8", 0]
    for index, frame in enumerate(times):
        node = str(40 + index)
        flow[node] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": positive,
                "latent": ["8", 1],
                "vae": ["4", 0],
                "image": ["17", 0],
                "frame_idx": frame,
            },
        }
        positive = [node, 0]
    flow["9"]["inputs"]["conditioning"] = positive
    return times


def condition_continuous(flow, uploaded, denoise=0.08):
    """Start H3's own AV sampler on a full H3 VAE encode of a controlled take."""
    flow["40"] = {"class_type": "LoadVideo", "inputs": {"file": uploaded}}
    flow["41"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["40", 0]}}
    # MiniMaxH3VideoVAE owns its tiling, including its 17-frame temporal grid.
    flow["42"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["41", 0], "vae": ["4", 0]}}
    flow["43"] = {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["8", 1]}}
    flow["44"] = {
        "class_type": "LTXVConcatAVLatent",
        "inputs": {"video_latent": ["42", 0], "audio_latent": ["43", 1]},
    }
    flow["13"]["inputs"]["latent_image"] = ["44", 0]
    flow["11"]["inputs"]["denoise"] = denoise
    # The first and last approved image remain native H3 conditions. The
    # continuous latent supplies the intervening motion instead of hard waypoints.
    flow.pop("71", None)
    flow["9"]["inputs"]["conditioning"] = ["8", 0]


def condition_settled_pose(flow, end_image, visible_frames, role, lifted=None, previous_anchor_end=0,
                           *, reaction_cue=None):
    """Append the confirmed ending to any active H3 timing guide chain."""
    flow["70"] = {"class_type": "LoadImage", "inputs": {"image": end_image}}
    flow["8"]["inputs"]["last_frame"] = ["70", 0]
    positive = flow["9"]["inputs"]["conditioning"]
    if lifted:
        flow["72"] = {"class_type": "LoadImage", "inputs": {"image": lifted["load_image"]}}
        flow["73"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": positive,
                "latent": ["8", 1],
                "vae": ["4", 0],
                "image": ["72", 0],
                "frame_idx": lifted["frame"],
            },
        }
        positive = ["73", 0]
        previous_anchor_end = max(previous_anchor_end, lifted["frame"])
    tail = flow["8"]["inputs"]["length"] - 1
    at = max(round((0.70 if role == "reaction" else 0.94) * (visible_frames - 1)), previous_anchor_end + 3)
    if role == "reaction" and reaction_cue is not None:
        fps = float(flow["15"]["inputs"]["fps"])
        cue = max(0, min(visible_frames - 1, round(reaction_cue * fps)))
        if 0 < cue < visible_frames - 3:
            flow["74"] = {
                "class_type": "MiniMaxH3AddGuide",
                "inputs": {"positive": positive, "vae": ["4", 0], "latent": ["8", 1],
                           "image": flow["8"]["inputs"]["first_frame"], "frame_idx": cue},
            }
            positive = ["74", 0]
        # The confirmed opening carries the pre-cue gaze. Resolve the turn
        # into the neighbouring pose within one reaction beat after the cue.
        at = min(visible_frames - 1, cue + max(3, min(round(0.95 * fps), visible_frames // 3)))
    times = [tail]
    if at < visible_frames and at < tail:
        flow["71"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": positive,
                "latent": ["8", 1],
                "vae": ["4", 0],
                "image": ["70", 0],
                "frame_idx": at,
            },
        }
        positive = ["71", 0]
        times.insert(0, at)
    flow["9"]["inputs"]["conditioning"] = positive
    return times


def _command(
    port=PORT, service=SERVICE, models=None, node_names=NODES, *, vae_precision="fp16", comfy_root=None
):
    main = (comfy_root or DEPLOYMENT / "runtime/ComfyUI") / "main.py"
    command = [
        str(h3_python(DEPLOYMENT)),
        "-u",
        str(main),
        "--listen",
        "127.0.0.1",
        "--port",
        str(port),
        "--base-directory",
        str(service),
        "--models-directory",
        str(models or DEPLOYMENT / "models"),
        "--extra-model-paths-config",
        str(service / "node-paths.yaml"),
        "--offline",
        "--disable-api-nodes",
        "--lowvram",
        "--fast-disk",
        "--disable-pinned-memory",
        *(["--disable-async-offload", "--use-pytorch-cross-attention"] if compat07.enabled() else []),
        f"--{vae_precision}-vae",
        "--cache-none",
        "--disable-auto-launch",
        "--disable-all-custom-nodes",
        *(["--whitelist-custom-nodes", *node_names] if node_names else []),
    ]
    headroom = os.environ.get("VIDEOENGINE_H3_VRAM_HEADROOM_GIB")
    if port == PORT and headroom is not None:
        value = float(headroom)
        if not math.isfinite(value) or value < 0:
            raise ValueError("H3 的额外显存预留须为有限非负数，单位 GiB。")
        command.extend(["--vram-headroom", str(value)])
    return command


def _system(api, command):
    with api.open("/system_stats", timeout=4) as response:
        stats = json.load(response)
    system = stats.get("system", {})
    if system.get("argv") != command[2:]:
        port = command[command.index("--port") + 1]
        raise RuntimeError(f"{port} 端口已有其他服务；H3 工作台需要独立的本机端口。")
    if system.get("pytorch_version") != compat07.torch_version() or system.get("comfyui_version") != "0.46.0":
        raise RuntimeError(f"当前配置要求 PyTorch {compat07.torch_version()} 和 ComfyUI 0.46.0。")
    return system


def _startup_hint(log, offset):
    """Expose only error categories from this launch, never paths or log text."""
    try:
        with log.open("rb") as stream:
            stream.seek(max(offset, stream.seek(0, os.SEEK_END) - 16_384))
            tail = stream.read(16_384).decode("utf-8", "replace")
    except OSError:
        return ""
    codes = re.findall(r"\bWinError (\d{1,5})\b", tail)
    if codes and codes[-1] == "206":
        return "Windows 报告路径过长（WinError 206）。"
    if "DLL load failed" in tail or "Error loading" in tail and ".dll" in tail.lower():
        code = f"（WinError {codes[-1]}）" if codes else ""
        return f"DLL 加载异常{code}，请检查运行组件及路径长度。"
    if codes:
        return f"系统错误 WinError {codes[-1]}。"
    if "ModuleNotFoundError:" in tail:
        return "本地 Python 运行组件缺少模块。"
    return ""


def _stop_starting_child(child):
    """Only the process handle returned by this launch may be stopped."""
    if child.poll() is not None:
        return
    try:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if child.poll() is None:
            raise RuntimeError(f"启动失败后服务进程 {child.pid} 仍未退出，请勿重复启动。") from exc


def connect_runtime(
    port,
    service,
    model_directory,
    extra_paths,
    node_names,
    *,
    extra_packages=(),
    vae_precision="fp16",
    comfy_root=None,
):
    """Start or reconnect one isolated offline Comfy service on the shared CUDA runtime."""
    file_root = os.environ.get("VIDEOENGINE_COMFY_FILES")
    pythonpath = os.pathsep.join(map(str, compat07.torch_paths(DEPLOYMENT, extra_packages)))
    if file_root:
        from .comfy_files import FileComfy
        from .recovery import write_json
        service = Path(file_root).resolve() / str(port)
        (service / "custom_nodes").mkdir(parents=True, exist_ok=True)
        write_json(service / "node-paths.yaml", extra_paths)
        command = _command(port, service, model_directory, node_names,
                           vae_precision=vae_precision, comfy_root=comfy_root)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1",
                   CUDA_VISIBLE_DEVICES=os.environ.get("VIDEOENGINE_GPU_UUID", "0"), CUDA_CACHE_PATH=str(service / "cuda-cache"),
                   TORCHINDUCTOR_CACHE_DIR=str(service / "torch-cache"),
                   TRITON_CACHE_DIR=str(service / "triton-cache"),
                   PYTHONPATH=pythonpath, PYTHONNOUSERSITE="1")
        api = FileComfy(service, command, env)
        return api, _system(api, command)
    api = LocalComfy(f"http://127.0.0.1:{port}")
    command = _command(
        port, service, model_directory, node_names, vae_precision=vae_precision, comfy_root=comfy_root
    )
    with socket.socket() as sock:
        sock.settimeout(1)
        busy = sock.connect_ex(("127.0.0.1", port)) == 0
    if busy:
        system = _system(api, command)
        child = _started_services.get(port)
        if child is not None and child.args == command and child.poll() is None:
            api.runtime_process = child
    else:
        # Comfy enumerates its default custom_nodes directory as well as the extra path.
        (service / "custom_nodes").mkdir(parents=True, exist_ok=True)
        (service / "node-paths.yaml").write_text(json.dumps(extra_paths), encoding="utf-8")
        env = dict(
            os.environ,
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONUTF8="1",
            PYTHONPATH=pythonpath,
            PYTHONNOUSERSITE="1",
        )
        if compat07.enabled():
            env.update(CUDA_CACHE_PATH=str(service / "cuda-cache"),
                       TORCHINDUCTOR_CACHE_DIR=str(service / "torch-cache"),
                       TRITON_CACHE_DIR=str(service / "triton-cache"))
        if device := os.environ.get("VIDEOENGINE_GPU_UUID"):
            env["CUDA_VISIBLE_DEVICES"] = device
        log = service / "service.log"
        with log.open("ab") as stream:
            offset = stream.tell()
            child = subprocess.Popen(
                command,
                cwd=Path(command[2]).parent,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=stream,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        try:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                try:
                    system = _system(api, command)
                    break
                except OSError:
                    code = child.poll()
                    if code is not None:
                        hint = _startup_hint(log, offset)
                        raise RuntimeError(
                            f"工作台服务启动失败（端口 {port}，退出码 {code}）。{hint}请查看该服务的 service.log。"
                        ) from None
                    time.sleep(1)
            else:
                raise RuntimeError(f"工作台服务启动超时（端口 {port}，240 秒）。请查看该服务的 service.log。")
        except BaseException:
            _stop_starting_child(child)
            raise
        _started_services[port] = child
        api.runtime_process = child
    return api, system


def start_service():
    if not installed():
        raise RuntimeError("缺少已验证的本地 H3 环境、节点或权重。")
    models, nodes = _assets()
    node_paths = {"h3": {"custom_nodes": str(DEPLOYMENT / "service/custom_nodes")}}
    api, system = connect_runtime(PORT, SERVICE, DEPLOYMENT / "models", node_paths, NODES)
    info = api.read("/object_info")
    template = _workflow()
    missing = {n["class_type"] for n in template.values()} - info.keys()
    if missing:
        raise RuntimeError(f"H3 工作台缺少生成节点：{', '.join(sorted(missing))}")
    for node, field in (
        ("1", "unet_name"),
        ("2", "clip_name"),
        ("3", "projection"),
        ("4", "vae_name"),
        ("5", "attention"),
    ):
        target = template[node]
        spec = info[target["class_type"]]["input"]["required"][field]
        choices = spec[0] if isinstance(spec[0], list) else spec[1]["options"]
        if target["inputs"][field] not in choices:
            raise RuntimeError(f"H3 服务无法使用已验证的 {field} 配置。")
    return api, {
        "backend": "MiniMax-H3-FL2VA-W4A8",
        "endpoint": api.base,
        "comfyui": system["comfyui_version"],
        "pytorch": system["pytorch_version"],
        "argv": system["argv"],
        "models": models,
        "nodes": nodes,
    }
