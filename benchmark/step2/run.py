"""Run the fixed Step 2 image-to-video benchmark against a local ComfyUI server."""

import argparse
import csv
import ctypes
import hashlib
import io
import json
import math
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, parse, request


HERE = Path(__file__).resolve().parent
HARDWARE_REFERENCE = HERE / "本机预检.json"
DEFAULT_WORKFLOW = HERE / "workflow-cat.json"
MODEL_INPUTS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name"}


def write_json(path, obj):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalComfy:
    def __init__(self, endpoint):
        url = parse.urlsplit(endpoint)
        if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
                or url.username is not None or url.password is not None
                or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("Use a local HTTP origin, for example http://127.0.0.1:8188")
        self.base = endpoint.rstrip("/")
        self.opener = request.build_opener(request.ProxyHandler({}), NoRedirect())

    def open(self, route, data=None, content_type="application/json", timeout=30):
        req = request.Request(self.base + route, data, {"Content-Type": content_type})
        try:
            return self.opener.open(req, timeout=timeout)
        except error.HTTPError as exc:
            with exc:
                detail = exc.read(3000).decode("utf-8", "replace")
            raise RuntimeError(f"HTTP {exc.code} on {route}: {detail}") from exc

    def read(self, route, data=None, content_type="application/json"):
        with self.open(route, data, content_type) as response:
            return json.load(response)

    def upload(self, content, filename, mime):
        boundary = uuid.uuid4().hex
        part = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; '
                f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n').encode()
        body = part + content + f"\r\n--{boundary}--\r\n".encode()
        reply = self.read("/upload/image", body, f"multipart/form-data; boundary={boundary}")
        if reply.get("type", "input") != "input":
            raise ValueError(f"Unexpected ComfyUI upload location: {reply}")
        return "/".join(filter(None, [reply.get("subfolder"), reply["name"]]))


def unique_node(graph, kind):
    matches = [key for key, node in graph.items() if node["class_type"] == kind]
    if len(matches) != 1:
        raise ValueError(f"Expected one {kind}, found {len(matches)}")
    return matches[0]


def workflow_reference(workflow, graph):
    name = graph[unique_node(graph, "LoadImage")]["inputs"]["image"]
    if not isinstance(name, str) or Path(name).name != name:
        raise ValueError("Use --reference to select a local file for this LoadImage input")
    path = workflow.parent / name
    if path.is_file():
        return path
    # Experimental graphs stored elsewhere may still name one of the two bundled images.
    if name in {"wan-example-cat.jpg", "step2-reference.png"} and (HERE / name).is_file():
        return HERE / name
    raise FileNotFoundError(f"Workflow reference {path} not found; specify --reference")


def verify_nodes(graph, info):
    missing = {node["class_type"] for node in graph.values()} - info.keys()
    if missing:
        raise RuntimeError(f"ComfyUI is missing required nodes: {sorted(missing)}")
    model_names = {}
    for kind, field in MODEL_INPUTS.items():
        selected = graph[unique_node(graph, kind)]["inputs"][field]
        spec = info[kind]["input"]["required"][field]
        choices = spec[0] if isinstance(spec[0], list) else spec[1].get("options", [])
        if selected not in choices:
            raise RuntimeError(f"Required model absent from {kind}.{field}: {selected}")
        model_names[kind] = selected
    return model_names


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in ("total", "available", "page_total",
                                              "page_free", "virtual_total", "virtual_free", "extended")
    ]


def ram_sample():
    if sys.platform != "win32":
        return None
    state = MemoryStatus()
    state.length = ctypes.sizeof(state)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        return {"total_mib": state.total // 2**20, "used_mib": (state.total - state.available) // 2**20}
    return None


def gpu_sample():
    fields = "index,name,driver_version,memory.total,memory.used,memory.free"
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, errors="replace", check=True, timeout=5)
        rows = csv.reader(io.StringIO(result.stdout), skipinitialspace=True)
        return [{"index": int(i), "name": name, "driver": driver, "total_mib": int(total),
                 "used_mib": int(used), "free_mib": int(free)} for i, name, driver, total, used, free in rows]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def snapshot():
    return {"utc": datetime.now(timezone.utc).isoformat(), "gpus": gpu_sample(), "system_ram": ram_sample()}


def host_identity():
    host = {"os": sys.platform, "architecture": platform.machine(), "cpu": platform.processor()}
    if sys.platform == "win32":
        import winreg
        version = sys.getwindowsversion()
        host.update(windows_major=version.major, windows_build=version.build,
                    windows_product_type=version.product_type)
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as cpu:
                host["cpu"] = winreg.QueryValueEx(cpu, "ProcessorNameString")[0].strip()
        except OSError:
            pass  # CPU is recorded for comparison; the driver and CPU name are not admission criteria.
    return host


def check_hardware(hardware, host, reference):
    gpu_ref, = reference["nvidia_devices"]
    gpus = hardware.get("gpus") or []
    ram_mib = (hardware.get("system_ram") or {}).get("total_mib")
    if (not host.get("os") or not host.get("architecture") or not gpus or not ram_mib
            or any(not gpu.get("name") or not gpu.get("total_mib") for gpu in gpus)):
        return "unverified", ["Missing system architecture, physical memory or NVIDIA GPU identification/capacity"]
    if host["os"] == "win32" and not all(host.get(k) for k in ("windows_major", "windows_build", "windows_product_type")):
        return "unverified", ["Missing Windows version or product type"]

    mismatches = []
    if (host["os"] != "win32" or host["windows_major"] != 10 or host["windows_build"] < 22000
            or host["windows_product_type"] != 1 or host["architecture"].lower() not in {"amd64", "x86_64"}):
        mismatches.append("Requires Windows 11 x64 workstation")
    if len(gpus) != 1 or gpus[0]["name"].strip().casefold() != gpu_ref["name"].strip().casefold():
        mismatches.append(f"Requires exactly one NVIDIA GPU matching {gpu_ref['name']}")
    elif abs(gpus[0]["total_mib"] - gpu_ref["dedicated_total_MiB"]) > 256:
        mismatches.append("Dedicated GPU memory differs from the reference by over 256 MiB")
    if abs(ram_mib - reference["system_memory_bytes"] / 2**20) > 1024:
        mismatches.append("Physical system memory differs from the reference by over 1 GiB")
    return ("non_target" if mismatches else "target"), mismatches


def observe(metrics, sample):
    metrics["samples"] += 1
    ram = sample["system_ram"]
    if ram:
        metrics["peak_system_ram_used_mib"] = max(metrics["peak_system_ram_used_mib"] or 0, ram["used_mib"])
    for gpu in sample["gpus"]:
        key = str(gpu["index"])
        peaks = metrics["gpu_observations"].setdefault(key, {"max_used_mib": 0, "min_free_mib": gpu["free_mib"]})
        peaks["max_used_mib"] = max(peaks["max_used_mib"], gpu["used_mib"])
        peaks["min_free_mib"] = min(peaks["min_free_mib"], gpu["free_mib"])


def mp4_descriptor(history, output_id):
    node_output = history.get("outputs", {}).get(output_id, {})
    for items in node_output.values():
        if not isinstance(items, list):
            continue
        for item in items:
            if (isinstance(item, dict) and item.get("type") == "output"
                    and str(item.get("filename", "")).lower().endswith(".mp4")):
                return {key: item.get(key, "") for key in ("filename", "subfolder", "type")}
    raise RuntimeError("Completed history contains no MP4 for the SaveVideo node")


def save_video(api, descriptor, path):
    part = path.with_suffix(".mp4.part")
    with api.open("/view?" + parse.urlencode(descriptor), timeout=60) as response, part.open("wb") as dest:
        shutil.copyfileobj(response, dest)
    with part.open("rb") as source:
        if source.read(12)[4:8] != b"ftyp":
            raise ValueError("Downloaded output has no MP4 file type header")
    part.replace(path)


def probe_video(path):
    if not shutil.which("ffprobe"):
        return None
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=codec_name,width,height,avg_frame_rate,nb_frames,duration",
                             "-of", "json", str(path)], capture_output=True, text=True, check=True, timeout=60)
    streams = json.loads(result.stdout)["streams"]
    if not streams or not streams[0].get("width") or not streams[0].get("height"):
        raise ValueError("ffprobe found no video stream in the downloaded MP4")
    return streams[0]


def capture_load_events(log, offset, dest):
    """Use only unambiguous timestamped request/completion pairs in this job's log."""
    with log.open("rb") as source:
        source.seek(offset)
        chunk = source.read()
    dest.write_bytes(chunk)
    pending = []
    intervals = []
    for line in chunk.decode("utf-8", "replace").splitlines():
        stamp = re.match(r"^\[(\d{4}-\d\d-\d\d [\d:,\.]+)\]", line)
        if not stamp:
            continue
        at = datetime.fromisoformat(stamp.group(1).replace(",", "."))
        if "Requested to load " in line:
            pending.append((line.split("Requested to load ", 1)[1].strip(), at))
        elif match := re.search(r"Model (\S+) prepared for dynamic VRAM loading\.", line):
            model = match.group(1)
            requests = [(name, start) for name, start in pending if name == model]
            if len(requests) == 1:
                begin = requests[0][1]
                intervals.append({"model": model, "event": "dynamic_staging_ready",
                                  "requested_at": begin.isoformat(), "load_message_at": at.isoformat(),
                                  "request_to_load_message_seconds": (at - begin).total_seconds()})
            pending = [(name, start) for name, start in pending if name != model]
        elif "loaded completely;" in line or "loaded partially;" in line:
            if len(pending) == 1:
                model, begin = pending[0]
                intervals.append({"model": model, "requested_at": begin.isoformat(), "load_message_at": at.isoformat(),
                                  "request_to_load_message_seconds": (at - begin).total_seconds()})
            # Completion messages do not identify the model when several are requested together.
            pending.clear()
    return intervals


def run_job(api, graph, folder, label, timeout, report):
    sampler_id = unique_node(graph, "KSampler")
    output_id = unique_node(graph, "SaveVideo")
    graph[output_id]["inputs"]["filename_prefix"] = f"video/step2_{folder.name}_{label}"
    write_json(folder / f"{label}-workflow.json", graph)
    prompt_id = str(uuid.uuid4())
    baseline = snapshot()
    metrics = {"baseline": baseline, "samples": 0, "peak_system_ram_used_mib": None, "gpu_observations": {}}
    observe(metrics, baseline)
    job = {"label": label, "seed": graph[sampler_id]["inputs"]["seed"], "requested_prompt_id": prompt_id,
           "state": "submitting", "resource_observations": metrics}
    report["jobs"].append(job)
    write_json(folder / "report.json", report)
    print(f"{label}: submitting {prompt_id}", flush=True)
    start = time.monotonic()
    # Never retry this POST: a lost response can still mean the server accepted the job.
    payload = json.dumps({"prompt_id": prompt_id, "client_id": report["client_id"], "prompt": graph}).encode()
    try:
        reply = api.read("/prompt", payload)
    except (TimeoutError, error.URLError, ConnectionError) as exc:
        job["state"] = "submission_unconfirmed"
        raise RuntimeError(f"Submission outcome unknown; inspect the server queue/history for {prompt_id} "
                           f"or client {report['client_id']} before trying again") from exc
    prompt_id = reply["prompt_id"]  # Older servers may assign a different UUID.
    job.update(prompt_id=prompt_id, state="accepted")
    write_json(folder / "report.json", report)
    print(f"{label}: tracking {prompt_id}", flush=True)
    history = None
    while time.monotonic() - start < timeout:
        observe(metrics, snapshot())
        try:
            history = api.read("/history/" + parse.quote(prompt_id, safe="")).get(prompt_id)
        except (error.URLError, TimeoutError, ConnectionError):
            history = None  # Retry the read only.
        if history:
            break
        time.sleep(1)
    job["submit_to_history_seconds"] = round(time.monotonic() - start, 2)
    if not history:
        raise TimeoutError(f"ComfyUI outcome unknown for {prompt_id}; inspect its queue/history before another run")
    status = history.get("status", {})
    job["server_status"] = status
    job["state"] = status.get("status_str", "unknown")
    if not status.get("completed") or job["state"] != "success":
        raise RuntimeError(f"ComfyUI generation failed; see {label} server_status in report.json")
    events = status.get("messages", [])
    stamps = {name: data.get("timestamp") for name, data in events if isinstance(data, dict)}
    if isinstance(stamps.get("execution_success"), int) and isinstance(stamps.get("execution_start"), int):
        job["server_execution_seconds"] = (stamps["execution_success"] - stamps["execution_start"]) / 1000
    cached = [str(node) for name, data in events if name == "execution_cached" for node in data.get("nodes", [])]
    job["server_reported_cached_nodes"] = cached if "execution_cached" in stamps else None
    if sampler_id in cached:
        raise RuntimeError(f"{label} used a cached sampler output; timing is invalid")
    job["server_file"] = mp4_descriptor(history, output_id)
    video_path = folder / f"{label}.mp4"
    save_video(api, job["server_file"], video_path)
    job["submit_to_local_file_seconds"] = round(time.monotonic() - start, 2)
    job["ffprobe_video_stream"] = probe_video(video_path)
    job["state"] = "downloaded"
    write_json(folder / "report.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:8188")
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW, help="API workflow (default: workflow-cat.json)")
    parser.add_argument("--reference", type=Path, help="override the PNG or JPEG named by the workflow's LoadImage node")
    parser.add_argument("--single", action="store_true", help="submit once for a motion-quality trial")
    parser.add_argument("--output-dir", type=Path, default=HERE / "runs")
    parser.add_argument("--timeout-minutes", type=float, default=120, help="deadline for each submission")
    parser.add_argument("--exploratory", action="store_true", help="allow a non-target or unverified machine for comparison")
    parser.add_argument("--cold-start-confirmed", action="store_true",
                        help="operator confirms first request follows a fresh ComfyUI startup with unloaded weights")
    parser.add_argument("--server-log", type=Path, help="timestamped ComfyUI log to capture during each job")
    args = parser.parse_args()
    if not math.isfinite(args.timeout_minutes) or args.timeout_minutes <= 0:
        parser.error("--timeout-minutes must be positive and finite")
    api = LocalComfy(args.endpoint)
    client_id = str(uuid.uuid4())
    folder = args.output_dir.resolve() / (datetime.now().strftime("%Y%m%d-%H%M%S-") + client_id[:8])
    folder.mkdir(parents=True)
    report = {"client_id": client_id, "endpoint": api.base, "windows_version": platform.platform(),
              "cold_start_operator_confirmed": args.cold_start_confirmed, "exploratory_requested": args.exploratory,
              "timing_scope": "First and repeat include loading as needed and queue wait. Log intervals cover requests to load-completion messages, not isolated disk I/O. Missing intervals are unknown.",
              "resources_scope": "Whole machine, sampled about once per second plus API and nvidia-smi latency; missing readings are unknown.",
              "offload_policy": "ComfyUI runtime manages actual placement; consult its startup args and runtime log.",
              "visual_review": "pending", "state": "preflight", "jobs": []}
    print(f"Report: {folder / 'report.json'}", flush=True)
    try:
        hardware = snapshot()
        host = host_identity()
        hardware["host"] = host
        report["hardware"] = hardware
        reference_bytes = HARDWARE_REFERENCE.read_bytes()
        hardware_reference = json.loads(reference_bytes)
        report["hardware_reference"] = {"file": HARDWARE_REFERENCE.name, "observed_at": hardware_reference["observed_at"],
                                        "sha256": hashlib.sha256(reference_bytes).hexdigest()}
        status, differences = check_hardware(hardware, host, hardware_reference)
        report.update(target_hardware=status == "target", hardware_status=status, hardware_differences=differences)
        if status != "target" and not args.exploratory:
            raise RuntimeError(". ".join(differences))
        stats = api.read("/system_stats")
        system = stats.get("system", {})
        report["comfyui"] = {k: system.get(k) for k in ("comfyui_version", "pytorch_version", "python_version")}
        server_args = system.get("argv", [])
        cache_disabled = "--cache-none" in server_args
        report["repeat_seed_policy"] = "same seed (--cache-none)" if cache_disabled else "seed + 1 to invalidate diffusion cache"
        report["comfyui"]["memory_flags"] = [arg for arg in server_args if arg in
                                             {"--lowvram", "--novram", "--normalvram", "--highvram", "--cpu-vae",
                                              "--cache-none", "--disable-smart-memory", "--gpu-only", "--disable-async-offload",
                                              "--fast-disk", "--disable-pinned-memory", "--disable-dynamic-vram",
                                              "--enable-dynamic-vram", "--fp8_e4m3fn-unet", "--fp8_e5m2-unet"}]
        report["comfyui"]["devices"] = stats.get("devices", [])
        if not any(device.get("type") == "cuda" for device in report["comfyui"]["devices"]):
            raise RuntimeError("ComfyUI does not report an active CUDA device")
        queue = api.read("/queue")
        if queue["queue_pending"] or queue["queue_running"]:
            raise RuntimeError("ComfyUI has active work; run this measurement on an idle server")
        workflow_bytes = args.workflow.read_bytes()
        report["workflow_file"] = args.workflow.name
        graph = json.loads(workflow_bytes)
        reference_path = args.reference or workflow_reference(args.workflow, graph)
        reference = reference_path.read_bytes()
        extension = reference_path.suffix.lower()
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(extension)
        if mime is None:
            raise ValueError("Reference must be PNG or JPEG")
        report["reference_file"] = reference_path.name
        report["workflow_sha256"] = hashlib.sha256(workflow_bytes).hexdigest()
        report["reference_sha256"] = hashlib.sha256(reference).hexdigest()
        report["models"] = verify_nodes(graph, api.read("/object_info"))
        loaded_image = api.upload(reference, "step2-" + client_id + extension, mime)
        graph[unique_node(graph, "LoadImage")]["inputs"]["image"] = loaded_image
        sampler = graph[unique_node(graph, "KSampler")]["inputs"]
        report["state"] = "running"
        for label in (("first",) if args.single else ("first", "repeat")):
            if label == "repeat" and not cache_disabled:
                sampler["seed"] = (sampler["seed"] + 1) % (2**64)
            offset = args.server_log.stat().st_size if args.server_log else 0
            try:
                run_job(api, graph, folder, label, args.timeout_minutes * 60, report)
            finally:
                if args.server_log and report["jobs"] and report["jobs"][-1]["label"] == label:
                    dest = folder / f"{label}-comfyui.log"
                    report["jobs"][-1]["loading_log_intervals"] = capture_load_events(args.server_log, offset, dest)
        report["state"] = "single_output_pending_visual_review" if args.single else "two_outputs_pending_visual_review"
    except (Exception, KeyboardInterrupt) as exc:
        report["state"] = "incomplete"
        report["error"] = str(exc) or type(exc).__name__
        print(report["error"], file=sys.stderr)
        return 1
    finally:
        write_json(folder / "report.json", report)
    print(f"Outputs saved to {folder}; normal-speed visual review is pending.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
