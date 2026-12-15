"""Start the local Wan service using the runtime and weights verified in step 2."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.error
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The standalone Wan launcher must probe only the selected loopback port."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    cache = Path(os.environ.get("VIDEOENGINE_CACHE_ROOT", Path.home() / ".cache/VIDEOENGINE"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.environ.get("VIDEOENGINE_WAN_PORT", 8193)))
    parser.add_argument("--runtime", type=Path, default=cache / "step2" / "runtime")
    parser.add_argument("--models", type=Path, default=cache / "step2" / "models")
    parser.add_argument("--service-dir", type=Path, default=cache / "step3" / "comfy")
    args = parser.parse_args()
    base = args.service_dir.resolve()
    port = args.port
    py = Path(os.environ.get("VIDEOENGINE_PYTHON",
                             args.runtime / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")))
    main_py = args.runtime / "ComfyUI" / "main.py"
    models = args.models.resolve()
    low_memory = os.environ.get("VIDEOENGINE_PROFILE") == "compat6-cu128"
    flags = ["--lowvram", "--disable-async-offload", "--use-pytorch-cross-attention"] if low_memory else []
    for path in (py, main_py, models / "diffusion_models" / "wan2.2_ti2v_5B_fp16.safetensors",
                 models / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                 models / "vae" / "wan2.2_vae.safetensors"):
        if not path.is_file():
            parser.exit(1, f"Required local file missing: {path}\n")
    endpoint = f"http://127.0.0.1:{port}"
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def ready():
        try:
            with http.open(endpoint + "/system_stats", timeout=3) as response:
                info = json.load(response)["system"]
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                exc.close()
                return False
            raise
        argv = info.get("argv", [])
        return ("--offline" in argv and "--base-directory" in argv and "--models-directory" in argv
                and all(flag in argv for flag in flags)
                and (not low_memory or info.get("pytorch_version") == "2.10.0+cu128")
                and Path(argv[argv.index("--base-directory") + 1]).resolve() == base
                and Path(argv[argv.index("--models-directory") + 1]).resolve() == models)

    with socket.socket() as sock:
        sock.settimeout(1)
        busy = sock.connect_ex(("127.0.0.1", port)) == 0
    if busy:
        if ready():
            print(f"Local media service ready at {endpoint}")
            return
        parser.exit(1, f"Port {port} is already in use by a different service.\n")
    base.mkdir(parents=True, exist_ok=True)
    command = [str(py), "-u", str(main_py), "--listen", "127.0.0.1", "--port", str(port),
               "--base-directory", str(base), "--models-directory", str(models),
               "--offline", "--disable-all-custom-nodes", "--cache-none", "--fp8_e4m3fn-unet",
               "--fast-disk", "--disable-pinned-memory", "--disable-auto-launch", *flags]
    log = base / "service.log"
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONUTF8="1")
    if device := os.environ.get("VIDEOENGINE_GPU_UUID"):
        env["CUDA_VISIBLE_DEVICES"] = device
    with log.open("ab") as out:
        child = subprocess.Popen(command, cwd=main_py.parent, env=env, stdout=out, stderr=out,
                                 stdin=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline and child.poll() is None:
        try:
            if ready():
                print(f"Local media service ready at {endpoint} (pid {child.pid}); log {log}")
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(1)
    parser.exit(1, f"ComfyUI startup did not finish. See {log}\n")


if __name__ == "__main__":
    main()
