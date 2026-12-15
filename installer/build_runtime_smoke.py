"""Release-engineering check for the packaged Python/Comfy dependencies on Windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile


def run(command, root, environment, timeout=150):
    p = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"{Path(command[0]).name} returned {p.returncode}\n{p.stderr[-4000:]}")
    return p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("fresh_cache", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    descriptor = json.loads(args.archive.with_suffix(".json").read_bytes())
    with args.archive.open("rb") as stream:
        archive_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if archive_hash != descriptor["sha256"]:
        raise ValueError("Runtime archive does not match its descriptor")
    root = args.fresh_cache.resolve()
    root.mkdir(parents=True, exist_ok=True)
    # The independent model downloader can seed its own files in parallel;
    # never replace an existing runtime or infer from the developer installation.
    if (root / "h3-first-frame/runtime").exists() or (root / "step2/runtime").exists():
        raise ValueError(f"Requires a target without a previous Python/Comfy runtime: {root}")
    with zipfile.ZipFile(args.archive) as archive:
        for item in archive.infolist():
            target = (root / item.filename).resolve()
            if not target.is_relative_to(root) or target.exists():
                raise ValueError(f"Archive entry is outside the target or already exists: {item.filename}")
            archive.extract(item, root)
    print(f"Extracted runtime: {root}", flush=True)
    script_dir = root / "h3-first-frame/runtime/venv/Scripts"
    py = script_dir / "python.exe"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "VIDEOENGINE", "CONDA_", "UV_")) and k != "VIRTUAL_ENV"}
    windows = Path(os.environ["SystemRoot"])
    env.update(PATH=os.pathsep.join(map(str, [script_dir, root / "bin", windows / "System32", windows])),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", HF_HUB_OFFLINE="1")
    code = """
import json, sqlite3, sys, ssl, importlib.metadata as md
from pathlib import Path
import aiohttp, av, numpy, scipy, torch, torchvision, torchaudio, comfy_kitchen
from PIL import Image
root = Path(sys.argv[1])
mods = [aiohttp, av, numpy, scipy, torch, torchvision, torchaudio, comfy_kitchen, Image]
assert all(Path(m.__file__).resolve().is_relative_to(root) for m in mods)
assert Path(sys.base_prefix).resolve().is_relative_to(root)
assert torch.cuda.is_available(), "CUDA driver is not available"
measured = torch.tensor([2., 3.], device="cuda").square().sum().item()
assert measured == 13
print(json.dumps(dict(python=sys.version.split()[0], torch=torch.__version__, cuda=torch.version.cuda,
    device=torch.cuda.get_device_name(0), gpu_sum_squares=measured, kitchen=md.version("comfy-kitchen"),
    sqlite=sqlite3.sqlite_version, ssl=ssl.OPENSSL_VERSION)))
"""
    configurations = {"wan": [], "h3": [root / "h3-first-frame/runtime/cu130-packages"],
                      "ming": [root / "ming-image-0.2/packages", root / "h3-first-frame/runtime/cu130-packages"]}
    report = {"archive_sha256": archive_hash, "verification": "Extracted archive, private interpreter and GPU math",
              "path": str(root), "backends": {}}
    for name, paths in configurations.items():
        env["PYTHONPATH"] = os.pathsep.join(map(str, paths))
        out = run([str(py), "-B", "-c", code, str(root)], root, env)
        item = json.loads(out.stdout.strip().splitlines()[-1])
        if item["torch"] != "2.10.0+" + ("cu128" if name == "wan" else "cu130"):
            raise ValueError(f"Unexpected PyTorch overlay for {name}")
        if item["kitchen"] != ("0.2.42" if name == "ming" else "0.2.41"):
            raise ValueError(f"Unexpected kitchen overlay for {name}")
        report["backends"][name] = item
        print(name, item["torch"], item["device"], flush=True)
    server = root / "step3/text/runtime/llama-server.exe"
    reply = run([str(server), "--version"], root, env)
    text_version = (reply.stdout + reply.stderr).strip()
    if "12669" not in text_version:
        raise ValueError("Incorrect llama.cpp build number")
    report["llama"] = text_version
    report["passed"] = True
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
