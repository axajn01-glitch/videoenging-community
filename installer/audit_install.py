"""Exercise an unpacked Windows release with a temporary user profile and no developer PATH."""

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile


PYTHON = Path("h3-first-frame/runtime/venv/Scripts/python.exe")
COMFY = Path("h3-first-frame/runtime/ComfyUI")
CU130 = Path("h3-first-frame/runtime/cu130-packages")
MING = Path("ming-image-0.2/runtime/ComfyUI-026ed501e0acf92f3066cfe5075ca3b85629e31e")
STAGES = ["app", "h3", "ming", "wan"]
COMPAT = "compat6-cu128"
STANDARD = "standard-cu130"
SITE = PYTHON.parent / "Lib/site-packages"


def runtime_profile(slot):
    receipt = slot / "install-receipt.json"
    data = json.loads(receipt.read_bytes()) if receipt.exists() else {}
    profile = data.get("profile", STANDARD)
    check(profile in (COMPAT, STANDARD), "Unknown runtime profile in receipt")
    if profile == COMPAT:
        probe = data.get("compat_probe") or {}
        check(probe.get("passed") is True and probe.get("profile") == profile
              and [row.get("backend") for row in probe.get("checks", [])] == ["h3", "ming"],
              "No successful 07-B CUDA checks in receipt")
    return profile


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def within(path, directory):
    return Path(path).resolve().is_relative_to(Path(directory).resolve())


def require_file(root, path):
    path = Path(path).resolve()
    check(within(path, root) and path.is_file(), f"Required private file unavailable: {path}")
    return path


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def native_modules():
    psapi, kernel = ctypes.WinDLL("psapi", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    handle = kernel.GetCurrentProcess()
    psapi.EnumProcessModules.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD))
    psapi.GetModuleFileNameExW.argtypes = (wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD)
    count = 256
    while True:
        modules = (wintypes.HMODULE * count)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModules(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value <= ctypes.sizeof(modules):
            break
        count = needed.value // ctypes.sizeof(wintypes.HMODULE) + 16
    result = set()
    for module in modules[:needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        text = ctypes.create_unicode_buffer(32768)
        if not psapi.GetModuleFileNameExW(handle, module, text, len(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        result.add(Path(text.value).resolve())
    return sorted(result)


def isolated_environment(profile, cache, gpu_uuid):
    # The audit controller may be a developer interpreter; its environment does
    # not reach these child processes. Windows and the display driver are shared.
    temp, local, roaming = (profile / "Temp", profile / "AppData/Local", profile / "AppData/Roaming")
    for directory in (temp, local, roaming):
        directory.mkdir(parents=True)
    windows = Path(os.environ["SystemRoot"]).resolve()
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive", "ComSpec",
           "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "PATHEXT") if key in os.environ}
    env.update(PATH=os.pathsep.join(map(str, (cache / "bin", windows / "System32"))),
               USERPROFILE=str(profile), HOME=str(profile), HOMEDRIVE=profile.drive,
               HOMEPATH=str(profile)[len(profile.drive):], APPDATA=str(roaming), LOCALAPPDATA=str(local),
               TMP=str(temp), TEMP=str(temp), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               VIDEOENGINE_CACHE_ROOT=str(cache), VIDEOENGINE_PYTHON=str(cache / PYTHON))
    if gpu_uuid:
        env.update(CUDA_VISIBLE_DEVICES=gpu_uuid, VIDEOENGINE_GPU_UUID=gpu_uuid)
    return env


def run_binary(command, timeout=45):
    result = subprocess.run(list(map(str, command)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=timeout, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
    text = result.stdout.decode("utf-8", "replace")
    check(result.returncode == 0, f"{command[0]} returned {result.returncode}: {text[-600:]}")
    return text.strip()


def probe(args, slot, app, cache):
    private_python = require_file(cache, cache / PYTHON)
    check(Path(sys.executable).samefile(private_python), f"Unexpected Python: {sys.executable}")
    check(sys.flags.isolated and sys.flags.no_user_site, "User site or ambient Python path is enabled")
    check("PYTHONPATH" not in os.environ and "PYTHONHOME" not in os.environ, "A developer Python override leaked")
    # In the product the worker processes receive only these pinned private
    # PYTHONPATH entries. Construct the same precedence explicitly under -I.
    search = [app]
    profile = runtime_profile(slot)
    check(os.environ.get("VIDEOENGINE_PROFILE") == profile, "Runtime profile mismatch")
    overlay = [] if profile == COMPAT else [cache / CU130]
    if args.stage == "h3":
        search += [*overlay, cache / COMFY]
    elif args.stage == "ming":
        search += [cache / "ming-image-0.2/packages", *overlay, cache / MING]
    elif args.stage == "wan":
        search.append(cache / "step2/runtime/ComfyUI")
    sys.path[:0] = [str(path) for path in search]
    check(all(within(p, slot) for p in sys.path), f"Non-private Python search path: {sys.path}")
    external_commands = {name: shutil.which(name) for name in ("python", "py", "git", "pip", "ffmpeg", "ffprobe")}
    check(not any(path and not within(path, slot) for path in external_commands.values()),
          f"Developer tool visible: {external_commands}")
    modules = ["ssl", "sqlite3", "ctypes", "zlib", "numpy", "aiohttp", "PIL.Image"]
    details = {}
    if args.stage == "app":
        modules += ["videoengine.app", "videoengine.h3", "videoengine.first_frame_ming",
                    "videoengine.first_frame_editor", "videoengine.planner", "videoengine.editing", "installer.selfcheck"]
        from videoengine import first_frame_editor, first_frame_ming, h3, paths, planner
        routes = {name: str(path) for name, path in {
            "cache": paths.CACHE_ROOT, "h3_weights_and_worker": h3.DEPLOYMENT,
            "h3_python": paths.h3_python(h3.DEPLOYMENT), "h3_workflows": h3.PRESET, "h3_service": h3.SERVICE,
            "ming_comfy": first_frame_ming.COMFY_ROOT, "ming_models": first_frame_ming.CACHE,
            "ming_service": first_frame_ming.SERVICE, "h3_image_models": first_frame_editor.CACHE,
            "h3_image_service": first_frame_editor.SERVICE, "text_model": planner.CACHE,
            "text_service": planner.SERVICE}.items()}
        check(all(within(path, slot) for path in routes.values()), f"Project path escaped install: {routes}")
        details["routes"] = routes
        server = require_file(cache, planner.CACHE / "runtime/llama-server.exe")
        version = run_binary([server, "--version"])
        check("12669" in version, f"Unexpected llama.cpp build: {version}")
        details["llama_server"] = version.splitlines()[-6:]
        if not args.runtime_only:
            media_manifest = json.loads(require_file(app, app / "installer/ffmpeg-upstream.json").read_bytes())
            media_tools = {item["path"]: item for item in media_manifest["installed_files"]}
            for name in ("ffmpeg", "ffprobe"):
                exe = require_file(cache, cache / f"bin/{name}.exe")
                check(Path(external_commands[name]).samefile(exe), f"Wrong {name} executable")
                pinned = media_tools[f"bin/{name}.exe"]
                digest = sha(exe)
                check(exe.stat().st_size == pinned["bytes"] and digest == pinned["sha256"],
                      f"{name} did not match the pinned distribution")
                details[name] = {"version": run_binary([exe, "-version"]).splitlines()[0], "sha256": digest}
            frames = run_binary([cache / "bin/ffmpeg.exe", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                                 "color=s=16x16:d=0.04", "-frames:v", "1", "-f", "framemd5", "-"])
            check(any(row.startswith("0,") for row in frames.splitlines()), "FFmpeg did not decode a test frame")
            statuses = {name: bool(module.installed()) for name, module in
                        (("h3", h3), ("ming", first_frame_ming), ("h3_image", first_frame_editor))}
            check(statuses["h3"] and (args.selfcheck_only or all(statuses.values())),
                  f"Required model filenames, lengths or services failed: {statuses}")
            details["models"] = statuses
            manifest = json.loads(require_file(app, app / "installer/models.json").read_bytes())
            models, skipped = [], []
            for item in manifest["files"]:
                if args.selfcheck_only and not item["path"].startswith("h3-first-frame/models/"):
                    skipped.append({"path": item["path"], "present_in_slot": (cache / item["path"]).is_file()})
                    continue
                asset = require_file(cache, cache / item["path"])
                check(asset.stat().st_size == item["bytes"], f"Model size mismatch: {asset}")
                digest = sha(asset)
                check(digest == item["sha256"], f"Model hash mismatch: {asset}")
                models.append({"path": item["path"], "bytes": item["bytes"], "sha256": digest})
            if args.selfcheck_only:
                check(len(models) == 4, "Self-check expects four pinned H3 files")
            details.update(verified_models=models, other_model_files_outside_check=skipped)
    else:
        modules += ["torch", "folder_paths", "comfy_kitchen"]
        import torch
        use_base = args.stage == "wan" or profile == COMPAT
        version = "2.10.0+cu128" if use_base else "2.10.0+cu130"
        check(torch.__version__ == version and torch.cuda.is_available(),
              f"Unexpected torch runtime or CUDA not available: {torch.__version__}")
        details.update(torch_version=torch.__version__, cuda_runtime=torch.version.cuda,
                       gpu=torch.cuda.get_device_name(0), compiled_arches=torch.cuda.get_arch_list())
        check(within(torch.__file__, cache / (SITE if use_base else CU130) / "torch"),
              "Worker loaded torch from an unexpected directory")
    explicit = {}
    for name in modules:
        module = importlib.import_module(name)
        if name in sys.builtin_module_names and module.__spec__.origin == "built-in":
            explicit[name] = "built-in"
        else:
            explicit[name] = str(require_file(slot, module.__file__))
    # Audit transitive Python imports, plus native DLLs already loaded in this specific probe.
    # __main__ is the audit script, which older packages can execute from the temporary audit directory.
    files = sorted({str(Path(module.__file__).resolve()) for name, module in list(sys.modules.items())
                    if name != "__main__" and getattr(module, "__file__", None)
                    and not str(module.__file__).startswith("<")})
    outside = [p for p in files if not within(p, slot)]
    check(not outside, f"External Python dependencies: {outside}")
    native = native_modules()
    os_dir = Path(os.environ["SystemRoot"])
    others = [str(p) for p in native if not (within(p, os_dir) or within(p, slot))]
    check(not others, f"External native modules: {others}")
    # The Windows inbox UCRT and NVIDIA driver are intentional host dependencies.
    # A system-wide VC redistributable or CUDA Toolkit could hide a missing private DLL.
    redist = ("vcruntime140", "msvcp140", "concrt140", "cudart64", "cublas", "cudnn", "cusparse",
              "cusolver", "cufft", "nvrtc64", "torch_", "python3", "libomp")
    global_redist = [str(p) for p in native if p.name.lower().startswith(redist) and not within(p, slot)]
    check(not global_redist, f"Dependency resolved from system-wide redistributable: {global_redist}")
    return {"stage": args.stage, "executable": sys.executable, "prefix": sys.prefix, "search_path": sys.path,
            "resolved_commands": external_commands, "imports": explicit, "python_dependency_files": len(files),
            "private_native": [str(p.relative_to(slot)) for p in native if within(p, slot)],
            "windows_native": [str(p) for p in native if within(p, os_dir)], **details}


def verify_archives(release, app, cache):
    manifest_path = release / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    anchors = {"app": ["videoengine/app.py", "videoengine/paths.py", "web/app.js", "installer/selfcheck.py"],
               "runtime": [PYTHON.as_posix(), (PYTHON.parent / "python311.dll").as_posix(),
                           (CU130 / "torch/__init__.py").as_posix(), (COMFY / "main.py").as_posix()]}
    if manifest.get("version") == "1.6-step7b":
        anchors["app"] += ["installer/compat_probe.py", "videoengine/compat07.py"]
        anchors["runtime"] += [(SITE / "torch/version.py").as_posix()]
    results = {}
    for item in manifest["packages"]:
        role = item["role"]
        check(role in anchors and role not in results, f"Unexpected or duplicate package {role}")
        package = require_file(release, release / item["file"])
        check(package.stat().st_size == item["bytes"] and sha(package) == item["sha256"], f"Wrong release file {package}")
        target = app if role == "app" else cache
        files = {}
        with zipfile.ZipFile(package) as archive:
            for name in anchors[role]:
                actual = require_file(target, target / name).read_bytes()
                check(actual == archive.read(name), f"Installed anchor differs from package: {name}")
                files[name] = hashlib.sha256(actual).hexdigest()
        results[role] = {"archive_sha256": item["sha256"], "anchors": files}
    check(set(results) == set(anchors), "Incomplete release manifest")
    return {"manifest_sha256": sha(manifest_path), "packages": results}


def run(args):
    slot = args.slot.resolve(strict=True)
    app = (args.app or slot / "app").resolve(strict=True)
    cache = (args.cache or slot / "cache").resolve(strict=True)
    check(within(app, slot) and within(cache, slot), "Both private roots must be inside the specified version slot")
    if args.stage:
        return probe(args, slot, app, cache)
    report = {"scope": "Engineering check on the current Windows installation. A temporary profile and private "
                       "dependencies are used. No Windows account, network settings or registry are changed.",
              "operator_observation": None, "clean_machine_confirmed": False, "slot": str(slot),
              "mode": "runtime-only" if args.runtime_only else ("h3-selfcheck-dependencies" if args.selfcheck_only
                                                               else "installed-dependencies"), "checks": [],
              "passed": False}
    started = time.monotonic()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if args.release:
            report["release"] = verify_archives(args.release.resolve(strict=True), app, cache)
        py = require_file(cache, cache / PYTHON)
        with tempfile.TemporaryDirectory(dir=args.output.parent.resolve()) as work:
            temp = Path(work).resolve()
            profile = temp / "new-profile"
            env = isolated_environment(profile, cache, args.gpu_uuid)
            report["profile"] = env["VIDEOENGINE_PROFILE"] = runtime_profile(slot)
            env.update(CUDA_CACHE_PATH=str(temp / "cuda"), TORCH_HOME=str(temp / "torch"),
                       XDG_CACHE_HOME=str(temp / "xdg"), HF_HOME=str(temp / "hf"))
            report.update(path=env["PATH"], profile_created_empty=True, ambient_pythonpath=False)
            script = temp / "probe.py"
            shutil.copyfile(Path(__file__).resolve(), script)
            report["probe_sha256"] = sha(script)
            for stage in STAGES:
                out = temp / f"{stage}.json"
                command = [str(py), "-I", "-B", "-X", "utf8", str(script), "--slot", str(slot), "--app",
                           str(app), "--cache", str(cache), "--output", str(out), "--stage", stage]
                if args.runtime_only:
                    command.append("--runtime-only")
                elif args.selfcheck_only:
                    command.append("--selfcheck-only")
                result = subprocess.run(command, cwd=profile, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        timeout=600, creationflags=subprocess.CREATE_NO_WINDOW)
                data = json.loads(out.read_bytes()) if out.is_file() else {"stage": stage, "error":
                       result.stdout.decode("utf-8", "replace")[-1800:], "exit_code": result.returncode}
                report["checks"].append(data)
                check(result.returncode == 0 and not data.get("error"), f"{stage}: {data.get('error')}")
            report["passed"] = True
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        report["seconds"] = round(time.monotonic()-started, 3)
        save(args.output, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", required=True, type=Path)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--release", type=Path, help="Verify the two release archives and installed anchor bytes")
    parser.add_argument("--gpu-uuid")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--runtime-only", action="store_true", help="Skip model and FFmpeg availability before download")
    mode.add_argument("--selfcheck-only", action="store_true", help="Verify FFmpeg and H3's four self-check weights; "
                      "report other models as outside this engineering run")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stage", choices=STAGES, help=argparse.SUPPRESS)
    options = parser.parse_args()
    try:
        data = run(options)
        if options.stage:
            save(options.output, data)
        elif not data.get("passed"):
            sys.exit(1)
    except Exception as exc:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        save(options.output, {"stage": options.stage, "error": str(exc), "traceback": traceback.format_exc()})
        sys.exit(1)
