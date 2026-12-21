"""Build the x64 Windows distribution from the matching locally verified runtime."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".videoengine" / "step7-build"
VERSION = "1.6.5-rc.1+a1.1"
RELEASE = "VIDEOENGINE-Windows-x64"
FACE = "third_party/facepose/mediapipe_face_fp32.safetensors"
FACE_SHA = "a98c4806081d40eba35102a0f6dc0000c2e1388b72cf24e691703d0605bd888a"
PINNED_JSON = {
    "installer/download_ranges.json": "cfcd66246bb3cbbc2a6383c72c6f09bd935e79f48066f833f268c7b146f30b32",
    "installer/build_runtime.lock.json": "766e36a0847504350d1192b3bcc77e9b1d7ab308e2d5c0b1aa9d71d5c7e0788d",
    "installer/models.json": "68f29fb2aa76e76ce8d906b47c905283ea7f2903b42cdba562a310e2e0e3ae6e",
    "installer/ffmpeg-upstream.json": "ba3fc029cea5b3b2c5f5d6b4e692ff7a7579dd94926a699afead229d4010b5fc",
}
LICENSE_FILES = {
    "LICENSE", "installer/THIRD_PARTY.md",
    *("installer/licenses/" + name for name in (
        "Apache-2.0.txt", "ClipProj-node.txt", "Comfy-workflow-templates.txt",
        "ComfyUI-frontend-NOTICES.txt", "ComfyUI-frontend.txt", "GPL-2.0.txt", "GPL-3.0.txt",
        "H3-workflow.txt", "LGPL-2.1.txt", "llama.cpp.txt", "Ming-Image.txt", "MiniMax-H3-Image.txt",
        "MiniMax-H3.txt", "NOTICE", "PyAV-FFmpeg-sources.json", "PyOpenGL.txt", "sentencepiece.txt",
        "spandrel.txt", "Spectrum-COPYRIGHT.txt", "tokenizers.txt",
    )),
}
BOOT_FILES = (
    "README.md", "工作步骤.md", "installer/BUILD.md", "installer/INSTALL.md",
    "installer/setup.ps1", "installer/setup-core.ps1", "installer/setup-ui.ps1",
    "installer/open.ps1", "installer/channels.ps1", "installer/environment.ps1", "installer/preflight.ps1", "installer/models.json",
    "installer/ffmpeg-upstream.json", "installer/uninstall-entry.ps1",
    "tools/uninstall/Uninstall-VIDEOENGINE.cmd", "tools/uninstall/Uninstall-VIDEOENGINE.ps1",
)
APP_FILES = (
    "installer/download_ranges.json",
    "web/app.js", "web/index.html", "web/styles.css", "web/favicon.svg",
    "web/draft-core.js", "web/draft-board.js", "web/draft-editor.js",
    "web/draft-board.css", "web/draft-editor.css",
    "web/film-branches.js", "web/film-branches.css", "web/cut-desk.js", "web/cut-desk.css",
    "web/quick-settings.js", "web/quick-settings.css",
    "web/particle-home.js", "web/particle-home.css",
    "web/cadence.js", "web/cadence.css",
    "web/film-review.js", "web/film-review.css",
    "web/shot-review.js", "web/shot-review.css",
    "web/handoff.js", "web/handoff.css",
    "web/creator.js", "web/creator.css",
    "web/scene-menu.js", "web/scene-menu.css",
    "third_party/facepose/LICENSE", "third_party/facepose/SOURCE.md", FACE,
    "third_party/pico/LICENSE", "third_party/pico/SOURCE.md", "third_party/pico/facefinder",
    "third_party/vimax/LICENSE", "third_party/vimax/SOURCE.md", "third_party/vimax/prompts.json",
    "tools/restore-volumes/Restore-Zip.cmd", "tools/restore-volumes/Restore-Zip.ps1",
    "installer/build_runtime.lock.json", "installer/SetupLauncher.cs", "installer/release_assets.py",
    "tools/start_media.py", "benchmark/step2/run.py", "benchmark/step2/workflow-cat.json",
    "benchmark/step2/workflow-guided.json", "benchmark/h3-first-frame/workflow.json",
    "benchmark/h3-first-frame/models.json", "benchmark/h3-first-frame/deployment.json",
    "benchmark/first-frame-models/h3-image/models.json", "benchmark/first-frame-models/ming/models.json",
    "installer/selfcheck.py", "installer/download.py", "installer/ffmpeg_upstream.py",
    "installer/INSTALL.md", "installer/BUILD.md", "installer/compat_probe.py", "videoengine/compat07.py",
)
MEDIA_FILES = {"Setup.exe", "app.zip", "manifest.json", "installer/runtime-inventory.json",
               *BOOT_FILES, *LICENSE_FILES}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def relative_files(patterns):
    return {p.relative_to(ROOT).as_posix() for pattern in patterns for p in ROOT.glob(pattern)
            if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith((".pyc", ".pyo"))}


def application_files():
    """Do not sweep third_party, web, installation logs or benchmark projects into a release."""
    return set(APP_FILES) | set(BOOT_FILES) | LICENSE_FILES | relative_files((
        "videoengine/*.py", "installer/*.py", "installer/tests/test*.py", "installer/tests/test*.ps1",
        "tests/test_compat_rc.py", "tests/test_installer*.py", "tests/test_step7*.py", "tests/step7*.ps1",
    ))


def check_pin(name, content):
    if name in PINNED_JSON:
        canonical = json.dumps(json.loads(content), sort_keys=True, separators=(",", ":")).encode()
        if hashlib.sha256(canonical).hexdigest() != PINNED_JSON[name]:
            raise ValueError("Release pin changed: " + name)
    if name == FACE and (len(content) != 5423900 or hashlib.sha256(content).hexdigest() != FACE_SHA):
        raise ValueError("Unrecognized face landmark model")
    if name.endswith((".safetensors", ".gguf", ".sqlite3", ".mp4")) and name != FACE:
        raise ValueError("Unexpected release data: " + name)


def source_zip(target, filenames, extra_files=None):
    size = 0
    extra_files = extra_files or {}
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(set(filenames) | extra_files.keys()):
            source = extra_files.get(name, ROOT / name)
            if name not in extra_files and source.resolve(strict=True) != ROOT / name:
                raise ValueError("Linked release input: " + name)
            content = source.read_bytes()
            check_pin(name, content)
            if name == "benchmark/h3-first-frame/deployment.json":
                # Only the immutable node pins are consumed at runtime. The benchmark
                # record also contains paths and download statistics from the workstation.
                pins = json.loads(content)["node_repos"]
                content = (json.dumps({"node_repos": pins}, ensure_ascii=False, indent=2) + "\n").encode()
            item = zipfile.ZipInfo(name, (2026, 12, 2, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, content)
            size += len(content)
    return size


def compile_launcher(target):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/reference:System.Windows.Forms.dll", f"/out:{target}",
                    str(ROOT / "installer/SetupLauncher.cs")], check=True)


def place_archive(source, target):
    if target.exists() and source.samefile(target):
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        copy = Path(scratch) / target.name
        try:
            os.link(source, copy)
        except OSError:
            shutil.copyfile(source, copy)
        os.replace(copy, target)


def build(args):
    runtime = args.runtime.resolve(strict=True)
    dest = args.output.resolve()
    if dest == (BUILD / RELEASE).resolve() or (dest.exists() and any(dest.iterdir())):
        raise ValueError("Choose a fresh output directory. Existing releases must be preserved.")
    commit = getattr(args, "source_commit", None)
    if commit is not None and not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("The complete source commit is required")
    if args.version == VERSION and args.channel != "preview":
        raise ValueError("This release candidate must use the preview channel")
    dest.mkdir(parents=True, exist_ok=True)
    bootstrap = set(BOOT_FILES) | LICENSE_FILES
    app = application_files()
    # The install payload itself contains the application and installer source.
    missing = sorted(name for name in app | bootstrap if not (ROOT / name).is_file())
    if missing:
        raise ValueError(f"Missing required release inputs: {missing}")
    with zipfile.ZipFile(runtime) as archive:
        expanded = sum(entry.file_size for entry in archive.infolist())
        if "h3-first-frame/runtime/venv/Scripts/python.exe" not in archive.namelist():
            raise ValueError("Portable H3 interpreter is absent from runtime.zip")
    inventory = runtime.with_name("runtime-inventory.json")
    if not inventory.is_file():
        inventory = runtime.parent / "installer/runtime-inventory.json"
    if not inventory.is_file():
        raise ValueError("Missing runtime-inventory.json from build_runtime.py")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
        work = Path(temporary)
        app_archive = work / "app.zip"
        app_size = source_zip(app_archive, app, {"installer/runtime-inventory.json": inventory})
        compile_launcher(work / "Setup.exe")
        for name in sorted(bootstrap):
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copyfile(inventory, work / "installer/runtime-inventory.json")
        packages = []
        for role, archive, size in (("app", app_archive, app_size), ("runtime", runtime, expanded)):
            packages.append({"role": role, "file": role + ".zip", "format": "zip",
                             "bytes": archive.stat().st_size, "expanded_bytes": size, "sha256": sha256(archive)})
        lock = json.loads((ROOT / "installer/build_runtime.lock.json").read_bytes())
        if (packages[1]["sha256"] != lock["archive"]["sha256"] or
                packages[1]["bytes"] != lock["archive"]["size"] or expanded != lock["archive"]["expanded_bytes"]):
            raise ValueError("Runtime archive differs from the qualified build_runtime.lock.json")
        if json.loads(inventory.read_bytes())["groups"] != lock["groups"]:
            raise ValueError("Inventory groups do not correspond to the locked runtime")
        manifest = {"schema": 1, "version": args.version, "channel": args.channel, "packages": packages}
        if commit:
            manifest["source_commit"] = commit
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if not getattr(args, "external_runtime", False):
            place_archive(runtime, dest / "runtime.zip")
        for source in sorted(work.rglob("*")):
            if source.is_file() and source.name != "manifest.json":
                target = dest / source.relative_to(work)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
        os.replace(work / "manifest.json", dest / "manifest.json")
    return manifest


def refresh_guide(manifest):
    rt = next(p for p in manifest["packages"] if p["role"] == "runtime")
    message = (
        f"videoenging {manifest['version']} ({manifest['channel']}) · 应用更新包\r\n"
        "仅供已有匹配运行组件的用户。初次安装请下载完整分卷。\r\n"
        "解压到新目录，保留原安装、模型、工作区与旧介质。请勿覆盖原程序。\r\n"
        "运行包必须与以下记录完全一致。安装器可直接复用已登记安装槽的匹配归档。\r\n"
        f"runtime.zip  {rt['bytes']} bytes  SHA-256 {rt['sha256']}\r\n"
        "若仅有原介质，解压到同一 NTFS 卷后，在新 Setup.exe 所在目录的 PowerShell 执行下行命令，"
        "将示例路径改成旧版 runtime.zip 的真实完整路径。请勿编辑共享文件。\r\n"
        "New-Item -ItemType HardLink -Path .\\runtime.zip -Target 'D:\\old-media\\runtime.zip'\r\n"
        "若无法复用，请使用完整分卷。双击 Setup.exe，按 installer/INSTALL.md 操作。\r\n"
        "测试版使用独立目录，请勿指向正式版安装目录。\r\n"
    )
    return message.encode("utf-8-sig")


def bundle(directory, output, *, refresh=False, runtime=None):
    """Create a transferable ZIP from the release allowlist, excluding build workspaces."""
    temp = output.with_suffix(output.suffix + ".part")
    with zipfile.ZipFile(temp, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for name in sorted(MEDIA_FILES):
            archive.write(directory / name, RELEASE + "/" + name)
        if refresh:
            manifest = json.loads((directory / "manifest.json").read_bytes())
            archive.writestr(RELEASE + "/UPDATE.txt", refresh_guide(manifest))
        else:
            archive.write(runtime or directory / "runtime.zip", RELEASE + "/runtime.zip")
    if output.exists():
        raise FileExistsError(output)
    temp.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=BUILD / "runtime.zip")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--channel", choices=("stable", "preview"), default="preview")
    parser.add_argument("--source-commit", help="Full 40-digit Git commit, when using a committed source snapshot")
    parser.add_argument("--external-runtime", action="store_true", help="Read and verify runtime.zip in place")
    parser.add_argument("--refresh", type=Path, help="Create a small ZIP for users with the same runtime")
    parser.add_argument("--bundle", type=Path, help="Also create a transferable single ZIP")
    args = parser.parse_args()
    for path in (args.bundle, args.refresh):
        if path and (path.exists() or path.with_suffix(path.suffix + ".part").exists()
                     or path.resolve().is_relative_to(args.output.resolve())):
            parser.error("Select a new ZIP filename outside the media directory.")
    if args.bundle and args.refresh and args.bundle.resolve() == args.refresh.resolve():
        parser.error("Use different filenames for complete media and the application update.")
    manifest = build(args)
    print(json.dumps(manifest, indent=2), flush=True)
    if args.bundle:
        bundle(args.output, args.bundle, runtime=args.runtime)
    if args.refresh:
        bundle(args.output, args.refresh, refresh=True)


if __name__ == "__main__":
    main()
