"""07-B. Run small, real CUDA 12.8 and W4A8 checks before acquiring any weights."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


PROFILE = "compat6-cu128"
PACKAGES = {"h3": "0.2.41", "ming": "0.2.42"}
# Both pinned wheels use the same module. These are the original and the
# exact guarded bytes recovered from the 546.30 red/blue-ball installation.
ORIGINAL = "565bab9b3ab7ce81a06f761812f7a775a465cebf20fecf15c9fd39590b6338b8"
GUARDED = "62c78bb5b4cd6a0e9feb6db7a86e151ea83a9f26089581ad347e20a285153ebb"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def roots():
    cache = Path(os.environ.get("VIDEOENGINE_PROBE_CACHE_ROOT") or os.environ["VIDEOENGINE_CACHE_ROOT"]).resolve()
    scripts = cache / "h3-first-frame/runtime/venv/Scripts"
    require(sys.flags.isolated and sys.dont_write_bytecode, "Probe needs isolated Python (-I -B).")
    require(Path(sys.executable).samefile(scripts / "python.exe"), "Unexpected private Python.")
    require(os.environ.get("VIDEOENGINE_PROFILE") == PROFILE, "Missing 07-B compatibility profile.")
    require(os.environ.get("CUDA_VISIBLE_DEVICES"), "GPU selection missing.")
    return scripts / "Lib/site-packages", cache / "ming-image-0.2/packages"


def attention_guard(data):
    """Reproduce the accepted 07-B fix; never patch an unknown dependency."""
    require(hashlib.sha256(data).hexdigest() == ORIGINAL, "注意力组件与锁定原件不符。")
    anchor = b'    """Return whether the compiled INT8 attention kernel supports this GPU."""\r\n'
    guard = (b'    # VIDEOENGINE 07-B: the bundled INT8 attention extension requires CUDA 13.\r\n'
             b'    # The quantized H3 decoder checks this function outside the backend registry.\r\n'
             b'    if os.environ.get("VIDEOENGINE_PROFILE") == "compat6-cu128":\r\n'
             b'        return False\r\n')
    data = data.replace(b"import math\r\n", b"import math\r\nimport os\r\n", 1)
    data = data.replace(anchor, anchor + guard, 1)
    require(hashlib.sha256(data).hexdigest() == GUARDED, "6 GB 注意力组件修复校验失败。")
    return data


def _publish(path, data, previous):
    # A slot may share files with an earlier version. Never edit a link in place.
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        new = Path(stage) / "new"
        new.write_bytes(data)
        require(new.read_bytes() == data, "注意力组件暂存校验失败。")
        if previous is None:
            # Windows rename refuses to overwrite an existing backup.
            new.rename(path)
        else:
            require(path.read_bytes() == previous, "注意力组件已变化，请重新检查安装。")
            new.replace(path)


def prepare_slot(output):
    """Only an installer probe may prepare its own new, private 6 GB slot."""
    packages = roots()
    slot = Path(__file__).resolve().parents[2]
    state = slot / "state"
    cache = slot / "cache"
    require(not os.environ.get("VIDEOENGINE_PROBE_CACHE_ROOT")
            and Path(os.environ["VIDEOENGINE_CACHE_ROOT"]).resolve() == cache
            and state.resolve(strict=True) == state and output.resolve() == state / "compat-probe.json",
            "6 GB 兼容修复仅适用于本次安装的独立目录。")
    paths = [base / "comfy_kitchen/sage_attention.py" for base in packages]
    backup = state / "07B-attention-original.py.bak"
    require(backup.resolve() == backup and all(path.resolve(strict=True) == path
            and path.is_relative_to(cache) for path in paths), "注意力组件或备份目录不匹配。")
    sources = [path.read_bytes() for path in paths]
    digests = [hashlib.sha256(data).hexdigest() for data in sources]
    require(all(value in (ORIGINAL, GUARDED) for value in digests), "注意力组件与锁定版本不符。")
    if backup.exists():
        require(hashlib.sha256(backup.read_bytes()).hexdigest() == ORIGINAL, "注意力组件原件备份不匹配。")
    if ORIGINAL in digests:
        require(not (slot / "install-receipt.json").exists(), "请勿修改已完成安装的运行组件。")
        original = sources[digests.index(ORIGINAL)]
        guarded = attention_guard(original)
        if not backup.exists():
            _publish(backup, original, None)
        for path, digest in zip(paths, digests):
            if digest == ORIGINAL:
                _publish(path, guarded, original)
    require(all(hashlib.sha256(path.read_bytes()).hexdigest() == GUARDED for path in paths),
            "6 GB 注意力修复未通过校验。")
    return dict.fromkeys(PACKAGES, GUARDED)


def exercise(torch, linear, device):
    # Each signed byte 0x99 holds two nibbles equal to 9 (zero point 8).
    # The normalized regular ConvRot Hadamard has row and column sums of one.
    # An all-ones row stays constant, so its dot product with unit weights is 256.
    opts = dict(device=device, dtype=torch.float16)
    x = torch.ones((32, 256), **opts)
    packed = torch.full((64, 128), -103, dtype=torch.int8, device=device)
    rel = torch.ones((64, 16), **opts)
    scale = torch.ones(64, dtype=torch.float32, device=device)
    result = linear(x, packed, rel, scale, out_dtype=torch.float16)
    require(result.device.type == device and tuple(result.shape) == (32, 64), "W4A8 device/shape mismatch")
    require(torch.allclose(result, torch.full_like(result, 256), atol=0.25, rtol=0), "W4A8 numeric mismatch")
    q = x.view(1, 1, 32, 256)
    attn = torch.nn.functional.scaled_dot_product_attention(q, q, q)
    require(torch.allclose(attn, torch.ones_like(q), atol=0.01, rtol=0), "SDPA numeric mismatch")
    return float(result[0, 0].item())


def backend(stage):
    site, ming = roots()
    kitchen = ming if stage == "ming" else site
    if stage == "ming":
        sys.path.insert(0, str(ming))
    import importlib.metadata as metadata
    import torch
    require(Path(torch.__file__).resolve().is_relative_to(site / "torch"), "Foreign torch path")
    require(torch.__version__ == "2.10.0+cu128" and torch.version.cuda == "12.8", "Wrong CUDA runtime")
    require(torch.cuda.is_available() and torch.cuda.device_count() == 1, "Selected CUDA device not available")
    import comfy_kitchen as ck
    require(Path(ck.__file__).resolve().is_relative_to(kitchen / "comfy_kitchen"), "Foreign kitchen path")
    version = metadata.version("comfy-kitchen")
    require(version == PACKAGES[stage], "Unexpected comfy-kitchen version: " + version)
    ck.registry.disable("cuda")
    ck.registry.disable("triton")
    from comfy_kitchen.backends.eager.w4a8_int8 import w4a8_int8_linear
    with torch.inference_mode():
        measured = exercise(torch, w4a8_int8_linear, "cuda")
        torch.cuda.synchronize()
    return dict(backend=stage, torch=torch.__version__, kitchen=version, device=torch.cuda.get_device_name(0),
                capability=list(torch.cuda.get_device_capability(0)), w4a8=measured, sdpa=True,
                peak_mib=round(torch.cuda.max_memory_allocated(0) / 2**20, 2))


def check_all(report):
    roots()
    for stage in PACKAGES:
        # Separate interpreters keep the two kitchen versions from shadowing each other.
        proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                               "--backend", stage], timeout=180, capture_output=True, encoding="utf-8",
                              errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            raise RuntimeError(f"{stage} CUDA 12.8 检查失败 ({proc.returncode})。"
                               + (proc.stderr or proc.stdout).strip()[-1200:])
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        require(data["backend"] == stage and data["sdpa"] and abs(data["w4a8"] - 256) <= 0.25,
                "Incomplete GPU check")
        report["checks"].append(data)


def run(output, prepare=False):
    start = time.monotonic()
    result = {"passed": False, "profile": PROFILE, "scope": "Small CUDA kernels only, no model inference",
              "gpu": os.environ.get("CUDA_VISIBLE_DEVICES"), "checks": []}
    try:
        if prepare:
            result["attention_sha256"] = prepare_slot(output)
        check_all(result)
        result["passed"] = True
    except Exception as exc:
        result["error"] = str(exc)
    result["seconds"] = round(time.monotonic() - start, 2)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix(".writing")
    temp.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(output)
    if not result["passed"]:
        print("兼容检测未通过，未开始本轮模型下载。请保留检测记录。", result["error"], file=sys.stderr)
        return 1
    print("CUDA 12.8 小规模计算通过。模型生成能力还需实际自检。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--backend", choices=PACKAGES)
    parser.add_argument("--prepare-slot", action="store_true")
    args = parser.parse_args()
    if args.backend:
        print(json.dumps(backend(args.backend)))
    else:
        sys.exit(run(args.output, args.prepare_slot))
