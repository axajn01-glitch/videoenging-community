"""Build the relocatable Windows x64 runtime from the verified Step 5A/6 installation.

Run with CPython 3.11 or newer on the build machine. Only the builder needs a
development environment. --write-lock is for intentionally enrolling a new
runtime after qualification, never a substitute for a release build's checks.
"""
import argparse
import csv
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
LOCK = Path(__file__).with_name("build_runtime.lock.json")
PYTHON = PurePosixPath("h3-first-frame/runtime/venv/Scripts")
MING = "ComfyUI-026ed501e0acf92f3066cfe5075ca3b85629e31e"
NODES = ["ComfyUI-ClipProj", "ComfyUI-Spectrum-MiniMax-H3"]
CHUNK = 4 * 1024 * 1024


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def walk(root, skip_dirs=()):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and d not in {"__pycache__", ".git"})
        for name in sorted(files):
            if not name.endswith((".pyc", ".pyo")):
                yield Path(folder, name)


def tree(root, prefix, skip_dirs=()):
    if not root.is_dir():
        raise FileNotFoundError(root)
    for path in walk(root, skip_dirs):
        yield path, PurePosixPath(prefix, path.relative_to(root).as_posix())


def distributions(site, target, inventory):
    """Use wheel RECORD ownership, keeping notices and excluding environment-local files."""
    infos = sorted(site.glob("*.dist-info"))
    if not infos:
        raise ValueError(f"Empty Python component directory: {site}")
    owned = set()
    for info in infos:
        metadata = BytesParser().parsebytes((info / "METADATA").read_bytes(), headersonly=True)
        inventory.append({
            "directory": str(target), "name": metadata["Name"], "version": metadata["Version"],
            "license": metadata.get("License-Expression") or (metadata.get("License") or "").split("\n")[0],
            "notices": [str(PurePosixPath(target, p.relative_to(site).as_posix()))
                        for p in sorted(info.rglob("*")) if p.is_file() and
                        (p.parent.name == "licenses" or any(x in p.name.upper() for x in ("LICENSE", "COPYING", "NOTICE")))],
            "upstream": metadata.get_all("Project-URL", []) or [metadata.get("Home-page") or
                        f"https://pypi.org/project/{metadata['Name']}/{metadata['Version']}/"],
        })
        with (info / "RECORD").open(encoding="utf-8", newline="") as f:
            for entry, _, _ in csv.reader(f):
                rel = PurePosixPath(entry.replace("\\", "/"))
                if rel.is_absolute() or ".." in rel.parts:
                    continue  # venv-specific command shims, documentation outside site-packages
                if rel.name in {"direct_url.json", "uv_cache.json", "INSTALLER", "REQUESTED", "nvperf_host.dll"}:
                    continue
                if rel.suffix in {".pyo", ".pyc"} or "__pycache__" in rel.parts or rel in owned:
                    continue
                path = site.joinpath(*rel.parts)
                if not path.is_file():
                    raise FileNotFoundError(path)
                owned.add(rel)
                yield path, PurePosixPath(target, rel)


def source_tree(directory, prefix):
    # Upstream source checkout only. Writable model/service/project areas are not sources.
    for path, target in tree(directory, prefix):
        first = path.relative_to(directory).parts[0]
        if first not in {"input", "output", "models", "temp", "user", "custom_nodes", ".ci", ".github"}:
            yield path, target


def crt_files(crt):
    # Microsoft.VC143.CRT is the application-local x64 redistributable set.
    # CPython 3.11.15 already carries matching vcruntime140{,_1}.dll.
    names = ("concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
             "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll", "vccorlib140.dll",
             "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll")
    for name in names:
        if name not in {"vcruntime140.dll", "vcruntime140_1.dll"}:
            yield crt / name, PYTHON / name
        yield crt / name, PurePosixPath("step3/text/runtime", name)


def default_crt():
    vs = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Microsoft Visual Studio/2022"
    found = sorted(vs.glob("*/VC/Redist/MSVC/14.44.35112/x64/Microsoft.VC143.CRT"))
    if not found:
        raise FileNotFoundError("Pass --crt with the Visual C++ x64 14.44.35211.0 release CRT files")
    return found[0]


def groups(cache, base, inventory, crt):
    def interpreter():
        for name in ("python.exe", "pythonw.exe", "python3.dll", "python311.dll", "vcruntime140.dll",
                     "vcruntime140_1.dll", "LICENSE.txt", "BUILD"):
            if (base / name).is_file():
                yield base / name, PYTHON / name
        yield from tree(base / "Lib", PYTHON / "Lib", {"site-packages"})
        for directory in ("DLLs", "tcl", "include", "libs"):
            yield from tree(base / directory, PYTHON / directory)
    yield "cpython", interpreter()
    site = cache / "h3-first-frame/runtime/venv/Lib/site-packages"
    yield "py311-cu128", distributions(site, PYTHON / "Lib/site-packages", inventory)
    for group, rel in (("cu130", "h3-first-frame/runtime/cu130-packages"),
                       ("ming-kitchen", "ming-image-0.2/packages")):
        yield group, distributions(cache / rel, PurePosixPath(rel), inventory)
    for group, rel in (("h3-comfy", "h3-first-frame/runtime/ComfyUI"),
                       ("wan-comfy", "step2/runtime/ComfyUI"),
                       ("ming-comfy", f"ming-image-0.2/runtime/{MING}")):
        yield group, source_tree(cache / rel, rel)
    for name in NODES:
        rel = f"h3-first-frame/service/custom_nodes/{name}"
        yield name, tree(cache / rel, rel, {".github"})
    rel = "step3/text/runtime"
    text_root = cache / rel
    names = {"llama-server.exe", "llama-server-impl.dll", "llama-completion.exe", "llama-completion-impl.dll",
             "llama-common.dll", "llama.dll", "mtmd.dll", "libomp.dll", "LICENSE-LLVM-OpenMP"}
    names.update(p.name for p in text_root.glob("ggml*.dll"))
    yield "llama-b12669", [(text_root / n, PurePosixPath(rel, n)) for n in sorted(names)]
    yield "msvc-x64-14.44.35211", crt_files(crt)


def add(archive, name, path):
    # Stable order, timestamps and compression settings, independent of checkout mtime.
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info._compresslevel = 1
    info.create_system = 0
    info.external_attr = 0x20
    info.file_size = path.stat().st_size
    h = hashlib.sha256()
    with path.open("rb") as src, archive.open(info, "w", force_zip64=(info.file_size > 2**31 - 1)) as dst:
        while block := src.read(CHUNK):
            h.update(block)
            dst.write(block)
    return h.digest(), info.file_size


def build(args):
    cfg = args.cache / "h3-first-frame/runtime/venv/pyvenv.cfg"
    base = args.python_base or Path(next(s.partition("=")[2].strip() for s in cfg.read_text().splitlines()
                                         if s.startswith("home =")))
    if not (base / "python311.dll").is_file():
        raise ValueError("Expected the qualified standalone x64 CPython 3.11 build")
    lock = None if args.write_lock else json.loads(LOCK.read_bytes())
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    inventory, checks, licenses, targets = [], {}, [], set()
    expanded = 0
    # Staging on the destination volume makes publication atomic.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".pack-") as tmp:
        archive_path = Path(tmp) / output.name
        with zipfile.ZipFile(archive_path, "w", allowZip64=True) as archive:
            for group, files in groups(args.cache, base, inventory, args.crt or default_crt()):
                group_hash = hashlib.sha256()
                count = group_bytes = 0
                for path, target in sorted(files, key=lambda item: str(item[1])):
                    name = str(target)
                    if name.lower() in targets:
                        raise ValueError(f"Overlapping package target: {name}")
                    targets.add(name.lower())
                    file_hash, size = add(archive, name, path)
                    group_hash.update(name.encode("utf-8") + b"\0" + file_hash)
                    count += 1
                    group_bytes += size
                    if any(x in path.name.upper() for x in ("LICENSE", "COPYING", "COPYRIGHT", "NOTICE")):
                        licenses.append(name)
                checks[group] = {"files": count, "bytes": group_bytes, "sha256": group_hash.hexdigest()}
                if not count or lock is not None and checks[group] != lock["groups"].get(group):
                    raise ValueError(f"Runtime source differs from the enrolled build: {group}")
                expanded += group_bytes
                print(group, count, group_bytes, flush=True)
        if lock is not None and set(checks) != set(lock["groups"]):
            raise ValueError("Runtime component set differs from the lock")
        save_json(output.with_name("runtime-inventory.json"), {
            "format": 1, "python": str(PYTHON / "python.exe"),
            "source_trees": [group for group in checks if "comfy" in group.lower()],
            "groups": checks, "distributions": inventory, "notice_files": licenses,
            "excluded_optional_components": [
                "torch/lib/nvperf_host.dll in cu128 and cu130: optional NVIDIA profiling library"
            ],
        })
        result = {"file": output.name, "role": "runtime", "destination": "cache",
                  "size": archive_path.stat().st_size, "expanded_bytes": expanded, "sha256": digest(archive_path)}
        identity = {key: result[key] for key in ("size", "expanded_bytes", "sha256")}
        if args.write_lock:
            save_json(LOCK, {"format": 1, "groups": checks, "archive": identity})
        elif lock["archive"] != identity:
            raise ValueError("The archive bytes differ from the qualified build. Use the same build Python/zlib.")
        archive_path.replace(output)
        save_json(output.with_suffix(".json"), result)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".videoengine/step7-build/runtime.zip")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/VIDEOENGINE")
    parser.add_argument("--python-base", type=Path)
    parser.add_argument("--crt", type=Path)
    parser.add_argument("--write-lock", action="store_true")
    build(parser.parse_args())
