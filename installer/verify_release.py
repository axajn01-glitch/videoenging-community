"""Check the Windows media against the original pins and its selected transfer formats."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import zipfile

# Also support python -I installer/verify_release.py.
if __package__:
    from . import build_release as build
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_release as build


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def check_update(directory, archive, manifest, hashes, *, refresh=False):
    """Read every file (including bootstrap and licenses), without extracting a second copy."""
    expected = dict(hashes)
    if refresh:
        expected.pop("runtime.zip")
        expected["UPDATE.txt"] = hashlib.sha256(build.refresh_guide(manifest)).hexdigest()
    prefix = build.RELEASE + "/"
    require(set(archive.namelist()) == {prefix + name for name in expected}, "Transfer ZIP members")
    require(len(archive.namelist()) == len(expected), "Duplicate transfer ZIP member")
    for name, check in expected.items():
        with archive.open(prefix + name) as packaged:
            require(digest(packaged) == check, "Transfer ZIP differs: " + name)


def check_application(app, directory, modern):
    names = set(app.namelist())
    require(len({n.casefold() for n in names}) == len(app.infolist()), "Duplicate application ZIP member")
    if modern:
        allowed = build.application_files() | {"installer/runtime-inventory.json"}
        require(names == allowed, f"Application files differ from source selection: {sorted(names ^ allowed)}")
        for file in build.MEDIA_FILES - {"Setup.exe", "manifest.json", "app.zip"}:
            require(app.read(file) == (directory / file).read_bytes(), "Bootstrap mismatch: " + file)
        require(set(json.loads(app.read("benchmark/h3-first-frame/deployment.json"))) == {"node_repos"},
                "Unexpected benchmark metadata")
        ranges = json.loads(app.read("installer/download_ranges.json"))
        require(ranges["manifest_sha256"] == hashlib.sha256(app.read("installer/models.json")).hexdigest(),
                "Download ranges are for a different model manifest")
        require(app.read("third_party/facepose/LICENSE").replace(b"\r\n", b"\n") ==
                app.read("installer/licenses/Apache-2.0.txt").replace(b"\r\n", b"\n") and
                build.FACE_SHA.encode() in app.read("third_party/facepose/SOURCE.md"), "Face model attribution")
    else:
        for path in (directory / "installer").rglob("*"):
            if path.is_file():
                name = path.relative_to(directory).as_posix()
                require(app.read(name) == path.read_bytes(), "Bootstrap mismatch: " + name)
    for name in names:
        require(not name.startswith((".", "/")) and "\\" not in name and ":" not in name and
                ".." not in name.split("/") and "__pycache__" not in name.split("/"), "Unsafe member: " + name)
        if name != build.FACE:
            require(not name.lower().endswith((".mp4", ".safetensors", ".gguf", ".sqlite3", ".db", ".env", ".part")),
                    "Unexpected model, film or project: " + name)
        body = app.read(name)
        if modern or name == build.FACE:
            build.check_pin(name, body)
    for needed in ("videoengine/app.py", "videoengine/h3.py", "web/index.html", "tools/start_media.py",
                   "installer/selfcheck.py", "installer/download.py", "installer/environment.ps1",
                   "installer/build_runtime.py", "installer/build_release.py", "installer/verify_release.py",
                   "installer/THIRD_PARTY.md", "LICENSE", "third_party/vimax/LICENSE", "third_party/pico/LICENSE"):
        require(needed in names, needed)
    return {name: hashlib.sha256(app.read(name)).hexdigest() for name in sorted(names)}


def verify(directory, bundle=None, *, runtime=None, refresh=None):
    manifest = json.loads((directory / "manifest.json").read_bytes())
    require(manifest.get("schema") == 1 and manifest.get("version"), "Unknown manifest")
    modern = manifest["version"] not in ("1.6-step7", "1.6-step7b", "1.6-step8r")
    if modern:
        require(manifest.get("channel") in ("preview", "stable"), "Release channel")
        require(manifest["version"] != build.VERSION or manifest["channel"] == "preview", "RC must use preview")
        if "source_commit" in manifest:
            require(re.fullmatch("[0-9a-f]{40}", manifest["source_commit"]), "Full source commit required")
    roles = {entry["role"]: entry for entry in manifest["packages"]}
    require(len(roles) == len(manifest["packages"]) == 2 and set(roles) == {"app", "runtime"}, "Package roles")
    runtime = runtime or directory / "runtime.zip"
    bundled = directory / "runtime.zip"
    if bundled.exists():
        require(bundled.samefile(runtime), "Ambiguous runtime input")
    files = {path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file()}
    if modern:
        require(files - {"runtime.zip"} == build.MEDIA_FILES, "Unexpected or missing media files")
    for role, entry in roles.items():
        require(entry["file"] == role + ".zip" and entry.get("format") == "zip", "Unexpected package path")
        path = runtime if role == "runtime" else directory / entry["file"]
        with path.open("rb") as stream:
            require(entry["bytes"] == path.stat().st_size and digest(stream) == entry["sha256"], str(path))
        with zipfile.ZipFile(path) as archive:
            require(sum(f.file_size for f in archive.infolist()) == entry["expanded_bytes"], "Unpacked size")
    exe = (directory / "Setup.exe").read_bytes()
    require(exe[:2] == b"MZ", "DOS header")
    offset = struct.unpack_from("<I", exe, 60)[0]
    require(exe[offset:offset + 4] == b"PE\0\0" and struct.unpack_from("<H", exe, offset + 4)[0] == 0x8664,
            "Windows x64 launcher")
    require(struct.unpack_from("<H", exe, offset + 24 + 68)[0] == 2, "Windows GUI subsystem")
    with zipfile.ZipFile(directory / "app.zip") as app:
        members = check_application(app, directory, modern)
        if modern or manifest["version"] == "1.6-step7b":
            for member in ("installer/compat_probe.py", "videoengine/compat07.py",
                           "installer/INSTALL.md", "installer/audit_install.py"):
                require(member in members, "Missing compatibility component: " + member)
            for suffix in (".cmd", ".ps1"):
                name = "tools/uninstall/Uninstall-VIDEOENGINE" + suffix
                require(app.read(name) == (directory / name).read_bytes(), "Uninstaller mismatch: " + name)
            with zipfile.ZipFile(runtime) as rt:
                root = "h3-first-frame/runtime/"
                for prefix, tag in (("venv/Scripts/Lib/site-packages/", "cu128"), ("cu130-packages/", "cu130")):
                    require(("2.10.0+" + tag).encode() in rt.read(root + prefix + "torch/version.py"),
                            "Unexpected PyTorch version: " + tag)
        lock = json.loads(app.read("installer/build_runtime.lock.json"))
        require(lock["archive"] == {"sha256": roles["runtime"]["sha256"], "size": roles["runtime"]["bytes"],
                                    "expanded_bytes": roles["runtime"]["expanded_bytes"]}, "Unexpected runtime")
        inventory = json.loads(app.read("installer/runtime-inventory.json"))
        require(inventory["groups"] == lock["groups"], "Inventory mismatch")
        weights = json.loads(app.read("installer/models.json"))["files"]
        ffmpeg = json.loads(app.read("installer/ffmpeg-upstream.json"))
        media = ffmpeg["files"]
    hashes = {name: build.sha256(directory / name) for name in sorted(files - {"runtime.zip"})}
    hashes["runtime.zip"] = roles["runtime"]["sha256"]
    download = sum(row["bytes"] for row in weights + media)
    result = {"verified": True, "version": manifest["version"], "channel": manifest.get("channel", "stable"),
              "source_commit": manifest.get("source_commit"), "manifest_sha256": hashes["manifest.json"],
              "windows_launcher": "x64 GUI", "runtime_in_media": bundled.exists(),
              "packages": roles, "python_distributions": len(inventory["distributions"]),
              "weights": len(weights), "weight_bytes": sum(row["bytes"] for row in weights),
              "first_install_http_payload_bytes": download,
              "fresh_install_bytes_with_reserve": download + sum(p["expanded_bytes"] for p in roles.values())
              + ffmpeg["installed_bytes"] + 2 * 1024**3,
              "media_sha256": hashes, "application_sha256": members}
    for key, path in (("bundle", bundle), ("refresh", refresh)):
        if path:
            with zipfile.ZipFile(path) as archive:
                check_update(directory, archive, manifest, hashes, refresh=key == "refresh")
            result[key] = {"name": path.name, "bytes": path.stat().st_size, "sha256": build.sha256(path)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--refresh", type=Path)
    parser.add_argument("--runtime", type=Path, help="Verify an external runtime in place")
    parser.add_argument("--output", type=Path)
    opt = parser.parse_args()
    result = verify(opt.directory, opt.bundle, runtime=opt.runtime, refresh=opt.refresh)
    if opt.output:
        with opt.output.open("x", encoding="utf-8") as target:
            json.dump(result, target, ensure_ascii=False, indent=2)
            target.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k not in ("application_sha256", "media_sha256")}, indent=2))
