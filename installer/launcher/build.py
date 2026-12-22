"""Build videoenging's standalone preview launcher with Windows' 64-bit .NET Framework compiler."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_delivery

VERSION = "1.0.0"
PAYLOAD_COMMIT = "ca9cf90c995d1e3790f778dafead07c9ef9fbc1f"
PAYLOAD_SHA = "ad791ecf177be33ffcae6df634a2bca89f76df825d9f5edf676746c74c6813bb"
INDEX_SHA = "e5455f7dafd32b373be68c4920edb00f1c34da1036237f178be04094ee1a685d"
MEDIA_NAME = "videoenging-1.6.6-rc.23-direct.11-windows-x64.zip"
EXE = "videoenging-Setup.exe"
SCRIPTS = ("Host.ps1", "Shell.ps1", "Import.ps1", "setup.ps1")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def icon(path):
    # Rasterize the three paths from the project's own web/favicon.svg into
    # a Windows multi-resolution icon. No external image libraries or network.
    paths = [[(0, 5), (7.4, 5), (14.5, 19.7), (10.7, 27)],
             [(12, 5), (19.2, 5), (20.9, 8.6), (17.2, 16.1)],
             [(24.6, 5), (32, 5), (21.3, 27), (13.9, 27)]]

    def inside(x, y, shape):
        return all((b[0]-a[0])*(y-a[1]) >= (b[1]-a[1])*(x-a[0])
                   for a, b in zip(shape, shape[1:]+shape[:1]))

    images = []
    for n in (16, 24, 32, 48, 64, 128):
        bitmap = bytearray(struct.pack("<IIIHHIIIIII", 40, n, n, 1, 32, 0, n*n*4, 0, 0, 0, 0))
        struct.pack_into("<I", bitmap, 8, 2*n)
        for row in reversed(range(n)):
            for col in range(n):
                x, y = (col+.5)*32/n, (row+.5)*32/n
                if max(abs(x-16)-10, 0)**2+max(abs(y-16)-10, 0)**2 > 36:
                    pixel = (0, 0, 0, 0)
                else:
                    px, py = (x-16)*1.22+16, (y-16)*1.22+16
                    pixel = (255, 218, 166, 255) if any(inside(px, py, s) for s in paths) else (44, 31, 21, 255)
                bitmap.extend(pixel)
        images.append((n, bitmap + bytes(((n+31)//32)*4*n)))
    data = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6+16*len(images)
    for n, body in images:
        data += struct.pack("<BBBBHHII", n, n, 0, 0, 1, 32, len(body), offset)
        offset += len(body)
    path.write_bytes(data + b"".join(body for _, body in images))


def verify_media(assets):
    require(sha((assets/"SHA256-DIRECT.txt").read_bytes()) == INDEX_SHA, "Unexpected direct.11 asset set")
    inner = verify_delivery.verify_assets(assets)
    require(inner["source_commit"] == PAYLOAD_COMMIT and inner["zip_sha256"] == PAYLOAD_SHA
            and inner["revision"] == "direct.11" and not inner["runtime_bundled"], "Incorrect base")
    return inner


def worker(assets):
    """Include only the 64-bit counter fix; leave every published ZIP member unchanged."""
    with zipfile.ZipFile(assets/MEDIA_NAME) as z:
        original = z.read("VIDEOENGINE-Windows-x64/installer/setup-core.ps1")
    core = (HERE.parent/"setup-core.ps1").read_bytes()
    old = b"::Min(16MB,[long]$Item.bytes-$offset)"
    new = b"::Min([long]16MB,[long]$Item.bytes-$offset)"
    require(original.count(old) == 1 and original.replace(old, new) == core, "Review changes to the pinned worker")
    start = core.index(b"function Get-VETrustedModelBytes(")
    end = core.index(b"function Get-VEInstallPlan(", start)
    body = (HERE/"setup.ps1").read_bytes()
    marker = b"# DIRECT11_BLOCK_COUNTER"
    require(body.count(marker) == 1, "Missing block counter integration")
    return body.replace(marker, core[start:end].rstrip())


def compiler():
    exe = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    require(exe.is_file(), "Windows x64 .NET Framework compiler required")
    return [str(exe), "/nologo", "/platform:x64", "/optimize+", "/warnaserror+",
            "/r:System.Web.Extensions.dll", "/r:System.Security.dll", "/r:System.Windows.Forms.dll",
            "/r:System.Drawing.dll", "/r:System.IO.Compression.dll"]


def clean(commit):
    require(git("rev-parse", "HEAD").decode().strip() == commit and re.fullmatch("[a-f0-9]{40}", commit)
            and not git("status", "--porcelain", "--untracked-files=all"), "Use the exact clean launcher commit")
    require(git("rev-parse", "HEAD^").decode().strip() == PAYLOAD_COMMIT, "Unexpected launcher parent")
    for raw in git("diff", "--name-only", "-z", PAYLOAD_COMMIT, commit).split(b"\0"):
        if not raw:
            continue
        name = raw.decode()
        require(name.startswith("installer/launcher/") or name in {
            "README.md", "工作步骤.md", "docs/management/STATUS.md", "tools/maintenance.py",
            "installer/INSTALL.md", "installer/BUILD.md", "installer/setup-core.ps1"}, "Outside launcher scope: "+name)
        data = (ROOT/name).read_bytes()
        require(data == git("show", commit+":"+name) and b"\x00" not in data
                and not verify_delivery.LOCAL.search(data), "Review changed source: "+name)
        data.decode("utf-8-sig")


def build(assets, folder, commit):
    if commit:
        clean(commit)
    inner = verify_media(assets)
    require(not folder.exists() or not any(folder.iterdir()), "Choose an empty destination")
    folder.mkdir(parents=True, exist_ok=True)
    output = folder/EXE
    with TemporaryDirectory(dir=folder.parent) as tmp:
        scratch = Path(tmp)
        icon(scratch/"launcher.ico")
        meta = scratch/"identity.cs"
        source = commit or "development"
        meta.write_text('using System.Reflection;\n'
                        '[assembly: AssemblyTitle("videoenging Preview Launcher")]\n'
                        '[assembly: AssemblyProduct("videoenging")]\n'
                        '[assembly: AssemblyVersion("'+VERSION+'.0")]\n'
                        '[assembly: AssemblyInformationalVersion("'+VERSION+'+'+source+'")]\n',
                        encoding="utf-8-sig")
        resources = {name: HERE/name for name in SCRIPTS}
        resources["setup.ps1"] = scratch/"setup.ps1"
        resources["setup.ps1"].write_bytes(worker(assets))
        resources["Release.zip"] = assets/MEDIA_NAME
        command = compiler() + ["/target:winexe", "/out:"+str(output), "/win32icon:"+str(scratch/"launcher.ico"),
                                "/win32manifest:"+str(HERE/"app.manifest")]
        command += ["/resource:"+str(path)+","+key for key,path in resources.items()]
        command += [str(meta), str(HERE/"Launcher.cs"), str(HERE/"Updates.cs")]
        hashes = {n:sha(p.read_bytes()) for n,p in resources.items()}
        subprocess.run(command, cwd=ROOT, check=True)
    report = dict(launcher_version=VERSION, launcher_commit=source, exe=EXE, exe_sha256=sha(output.read_bytes()),
                  bytes=output.stat().st_size, resources=hashes,
                  payload_manifest=inner["manifest_sha256"], payload_commit=inner["source_commit"],
                  payload_zip_sha256=inner["zip_sha256"], notices_sha256=inner["notices_sha256"])
    if commit:
        src = folder/("videoenging-launcher-"+VERSION+"-source.zip")
        src.write_bytes(git("archive","--format=zip","--prefix=videoenging/",commit))
        with zipfile.ZipFile(src) as z:
            require(z.comment == commit.encode() and z.testzip() is None, "Invalid source package")
            members = {n:z.read(n) for n in z.namelist() if not n.endswith("/")}
            verify_delivery.check_source_tree(commit,members)
        shutil.copyfile(assets/verify_delivery.NOTICES, folder/verify_delivery.NOTICES)
        shutil.copyfile(HERE/"INSTALL.md", folder/"INSTALL.md")
        report["files"] = {p.name:sha(p.read_bytes()) for p in sorted(folder.iterdir(), key=lambda item: item.name.casefold())}
        index = "".join(v+"  "+k+"\n" for k,v in report["files"].items()).encode()
        (folder/"SHA256SUMS.txt").write_bytes(index)
        report["index_sha256"] = sha(index)
        clean(commit)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--commit")
    mode.add_argument("--smoke", action="store_true", help="Local engineering build only, no delivery")
    args = parser.parse_args()
    print(json.dumps(build(args.assets.resolve(), args.output.resolve(), args.commit), indent=2))
