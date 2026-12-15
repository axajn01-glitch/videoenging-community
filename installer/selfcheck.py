"""Generate and decode a new short H3 shot after installation."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid

from PIL import Image, ImageDraw

from benchmark.step2.run import observe, probe_video, save_video, snapshot
from videoengine import compat07, h3, media
from videoengine.app import owner_lock
from videoengine.recovery import digest, write_json


WIDTH, HEIGHT, FRAMES = 480, 640, 39
STANDARD = (WIDTH, HEIGHT, FRAMES)
COMPAT_SPECS = compat07.COMPAT_SPECS
PROMPT = ("Locked camera, a small red rubber ball rolls slowly to the right on a wooden "
          "table, natural afternoon light, one ball, one continuous shot.")


def reference(path, spec=STANDARD):
    image = Image.new("RGB", (WIDTH, HEIGHT), "#d3dada")
    pen = ImageDraw.Draw(image)
    pen.rectangle((0, 338, WIDTH, HEIGHT), fill="#a98464")
    pen.ellipse((87, 427, 179, 442), fill="#725646")
    pen.ellipse((86, 353, 169, 436), fill="#c34134", outline="#9b352f", width=3)
    pen.ellipse((100, 363, 119, 378), fill="#ec8a76")
    if spec[:2] != image.size:
        image = image.resize(spec[:2], Image.Resampling.LANCZOS)
    image.save(path, format="PNG")


def verify_clip(path, spec=STANDARD):
    width, height, count = spec
    info = probe_video(path)
    if not info or (info["width"], info["height"], info["codec_name"], int(info["nb_frames"])) != (
            width, height, "h264", count):
        raise ValueError("自检片的画幅、编码或帧数与 H3 工单不一致。")
    hashes = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
         "-map", "0:v:0", "-f", "framemd5", "-"],
        capture_output=True, check=True, timeout=90,
    ).stdout.splitlines()
    frames = [line.rsplit(b",", 1)[-1].strip() for line in hashes if line and not line.startswith(b"#")]
    if len(frames) != count or len(set(frames)) < 2:
        raise ValueError("自检片未能完整解码为连续的不同画面。")
    return {**info, "decoded_frames": len(frames), "distinct_frames": len(set(frames))}


def _gpu_oom(error):
    # A driver error, a CPU allocation failure or a corrupt clip must not be
    # disguised as a successful test of a lower resolution.
    return bool(re.search(
        r"cuda(?: error)?[: ]+out of memory|cudaErrorMemoryAllocation|"
        r"torch\.cuda\.OutOfMemoryError|ran out of memory on your gpu|"
        r"gpu (?:is )?out of memory|cublas_status_alloc_failed|显存不足",
        str(error), re.I))


def _start_service(attempt, compat):
    # File workers exit after each job. A fresh attempt cannot retain the
    # failed worker's CUDA allocations. Respect the pressure test's own root.
    if not compat or os.environ.get("VIDEOENGINE_COMFY_FILES"):
        return h3.start_service()
    old = os.environ.get("VIDEOENGINE_COMFY_FILES")
    os.environ["VIDEOENGINE_COMFY_FILES"] = str(attempt / "services")
    try:
        return h3.start_service()
    finally:
        if old is None:
            del os.environ["VIDEOENGINE_COMFY_FILES"]
        else:
            os.environ["VIDEOENGINE_COMFY_FILES"] = old


def _sample(stop, metrics):
    while not stop.wait(2):
        observe(metrics, snapshot())


def _generate(attempt, spec, record, compat):
    image = attempt / "opening.png"
    reference(image, spec)
    print("正在校验并加载本地 H3 模型。", flush=True)
    api, runtime = _start_service(attempt, compat)
    try:
        write_json(attempt / "runtime.json", runtime)
        record.update(pytorch=runtime.get("pytorch"), backend=runtime["backend"])
        if record["pytorch"] != compat07.torch_version():
            raise RuntimeError(f"自检实际加载的 PyTorch 与所选配置不符：{record['pytorch']}")
        binding = media._upload_image(api, image)
        flow = h3.graph(PROMPT, binding["load_image"], secrets.randbits(32), *spec)
        print(f"正在本机生成短镜头（{spec[0]}×{spec[1]}，{spec[2]} 帧）。", flush=True)
        try:
            output = media._job(api, flow, attempt, "video", 1800,
                                lambda message: print(message, flush=True), output_node="16")
        except (RuntimeError, ValueError) as exc:
            if compat and _gpu_oom(exc):
                # The worker writes history just before exiting. Never overlap
                # a new inspection or render with that process.
                for proc in api.children.values():
                    try:
                        proc.wait(timeout=60)
                    except subprocess.TimeoutExpired as wait_error:
                        raise RuntimeError("显存不足后工作进程尚未退出，已停止重试。") from wait_error
                record["gpu_oom"] = True
            raise
        clip = attempt / "shot.mp4"
        save_video(api, output, clip)
        print("正在完整解码自检片。", flush=True)
        info = verify_clip(clip, spec)
        job = json.loads((attempt / "video-job.json").read_bytes())
        record.update(prompt_id=job["prompt_id"], opening_sha256=binding["sha256"],
                      video_sha256=digest(clip), clip="shot.mp4", stream=info)
    finally:
        media._release_models(api)


def run(directory):
    directory.mkdir(parents=True, exist_ok=True)
    compat = compat07.enabled()
    specs = COMPAT_SPECS if compat else (STANDARD,)
    with owner_lock(directory / "selfcheck.lock"):
        trials = []
        start = time.monotonic()
        for index, spec in enumerate(specs):
            attempt = directory / "runs" / uuid.uuid4().hex
            attempt.mkdir(parents=True)
            started = time.monotonic()
            metrics = {"samples": 0, "peak_system_ram_used_mib": None, "gpu_observations": {}}
            record = {"state": "running", "started": datetime.now(timezone.utc).isoformat(),
                      "profile": compat07.COMPAT if compat else "standard-cu130",
                      "width": spec[0], "height": spec[1], "frames": spec[2],
                      "run": attempt.name, "hardware": snapshot(), "metrics": metrics}
            observe(metrics, record["hardware"])
            write_json(directory / "verified.json", {**record, "attempts": trials})
            stop = threading.Event()
            monitor = threading.Thread(target=_sample, args=(stop, metrics), daemon=True)
            monitor.start()
            try:
                _generate(attempt, spec, record, compat)
                staged = directory / "shot.partial.mp4"
                shutil.copyfile(attempt / "shot.mp4", staged)
                staged.replace(directory / "shot.mp4")
                record["state"] = "passed"
            except Exception as exc:
                record.update(state="failed", error=str(exc))
                if not record.get("gpu_oom") or index + 1 == len(specs):
                    raise
                print("显存不足，已释放模型，改用 288×384 重试一次。", flush=True)
                continue
            finally:
                stop.set()
                monitor.join()
                record.update(seconds=round(time.monotonic() - started, 2),
                              finished=datetime.now(timezone.utc).isoformat())
                write_json(attempt / "result.json", record)
                trials.append({k: record[k] for k in ("run", "state", "width", "height", "frames",
                                                      "seconds", "metrics", "error") if k in record})
                write_json(directory / "verified.json", {
                    **record, "attempts": trials, "total_seconds": round(time.monotonic() - start, 2)})
            print(f"短镜头已生成并通过解码校验。{directory / 'shot.mp4'}", flush=True)
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    try:
        run(options.output.resolve())
    except Exception as exc:
        print(f"本机短镜头自检失败。{exc}", file=sys.stderr, flush=True)
        sys.exit(1)
