"""Direct upstream provisioning for an inactive videoenging cache (CPython 3.11+).

No installer archive is trusted merely because it has the expected name. The
signed-off build_runtime group hashes cover paths, contents and line endings.
Never use this module on a running installation. The caller owns the setup lock,
exclusive candidate directory and final activation transaction.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

HERE = Path(__file__).resolve().parent
META = json.loads((HERE / "origins.json").read_bytes())
TARGETS = META["targets"]
VC = "msvc-x64-14.44.35211"
LLAMA = "llama-b12669"
BLOCK = 1024 * 1024
MAX_SOURCE_ZIP = 128 * BLOCK


def retry_locked(action, transfer=None):
    """Retry only known Windows sharing violations, preserving all other errors."""
    for attempt in range(4):
        try:
            return action()
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (32, 33) or attempt == 3:
                raise
            if transfer:
                transfer.check_pause()
            time.sleep(1 + attempt)


def _regular(path):
    # Never follow an attacker-controlled junction when reusing a stage.
    try:
        s = path.lstat()
    except FileNotFoundError:
        return False
    if (getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or stat.S_ISLNK(s.st_mode)):
        raise ValueError(f"Links and junctions are not accepted: {path.name}")
    if stat.S_ISREG(s.st_mode) and s.st_nlink != 1:
        raise ValueError(f"Shared staged file: {path.name}")
    return True


def _directory(value):
    base = Path(os.path.abspath(value))
    if base == base.parent:
        raise ValueError("A private staging directory is required")
    for d in [*reversed(base.parents), base]:
        if _regular(d) and not d.is_dir():
            raise ValueError(f"Directory expected: {d.name}")
    return base


def _path(base, name):
    parts = name.split("/")
    if any(p in ("", ".", "..") or re.search(r'[<>:"\\|?*\x00-\x1f]|[. ]$', p)
           or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", p)
           for p in parts):
        raise ValueError(f"Unsafe member name: {name}")
    dest = base
    for part in parts:
        dest = dest / part
        _regular(dest)
    return dest


def _members(group):
    cfg = TARGETS[group]
    names = TARGETS[cfg.get("reuse", group)]["files"]
    if (len(names) != len(set(s.casefold() for s in names))
            or names != sorted(names) or len(names) != cfg["lock"]["files"]):
        raise ValueError(f"Noncanonical manifest: {group}")
    return [cfg["base"] + s for s in names]


def _check_lock():
    path = HERE.parent / "build_runtime.lock.json"
    if path.is_file():
        baseline = json.loads(path.read_bytes())["groups"]
        for group, info in TARGETS.items():
            if info["lock"] != baseline.get(group):
                raise ValueError(f"Candidate and installer runtime locks differ: {group}")


def _digest(rows, group):
    # Same ordered path + NUL + raw member SHA-256 format as build_runtime.py.
    h, count, size = hashlib.sha256(), 0, 0
    for name, data in rows:
        size += len(data)
        count += 1
        if size > TARGETS[group]["lock"]["bytes"]:
            raise ValueError(f"Oversize source group: {group}")
        h.update(name.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    result = {"files": count, "bytes": size, "sha256": h.hexdigest()}
    if result != TARGETS[group]["lock"]:
        raise ValueError(f"Runtime group differs from the qualified build: {group}")
    return result


def _url_ok(url):
    t = urlsplit(url)
    if (t.scheme != "https" or t.port not in (443, None)
            or t.username is not None or t.password is not None
            or t.hostname not in {"github.com", "release-assets.githubusercontent.com",
                                  "objects.githubusercontent.com", "codeload.github.com"}):
        raise ValueError("Non-upstream redirect refused")
    return url


class _GithubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _url_ok(newurl))


def _archive_hash(path, item):
    if not path.is_file():
        raise FileNotFoundError(path.name)
    if "sha256" in item:
        if path.stat().st_size != item["bytes"]:
            raise ValueError(f"Incorrect upstream file size: {path.name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                raise ValueError(f"Incorrect upstream SHA-256: {path.name}")
    elif not 0 < path.stat().st_size <= MAX_SOURCE_ZIP:
        raise ValueError(f"Invalid upstream source ZIP size: {path.name}")


def _acquire(downloads, item, online, transfer=None, *, repair=False):
    # GitHub ZIP wrappers may change. Mandatory content verification happens before _publish.
    filename = (f'{item["repo"].split("/")[-1]}-{item["ref"]}.zip'
                if "ref" in item else unquote(urlsplit(item["url"]).path.split("/")[-1]))
    target = _path(downloads, filename)
    partial = _path(downloads, filename + ".part")
    limit = item.get("bytes", MAX_SOURCE_ZIP)

    if online:
        # The isolated, offline --python-only bootstrap must not import adjacent modules.
        if __package__:
            from . import wheel_source as transport
        else:
            import wheel_source as transport
    if target.exists():
        try:
            _archive_hash(target, item)
            return target
        except ValueError:
            if not (online and repair):
                raise
            if transfer:
                transfer.update("repair")
            transport.quarantine(target)
    for attempt in range(2 if online and repair else 1):
        start = partial.stat().st_size if partial.exists() else 0
        if not online and not ("sha256" in item and start == limit):
            raise FileNotFoundError(f"Offline. Missing upstream archive: {filename}")
        if start > limit and online and repair:
            transport.quarantine(partial)
            start = 0
        if start > limit:
            raise ValueError(f"Invalid partial download: {filename}")
        if start < limit and not ("ref" in item and start and zipfile.is_zipfile(partial)):
            downloads.mkdir(parents=True, exist_ok=True)
            transport._acquire_bytes([item["url"]], partial, build_opener(_GithubRedirect()),
                                     _url_ok, limit, transfer, known=item.get("bytes", 0),
                                     checksum=item.get("sha256"))
        if transfer:
            transfer.update("check")
        try:
            _archive_hash(partial, item)
            if "ref" in item and not zipfile.is_zipfile(partial):
                raise ValueError(f"Upstream ZIP incomplete: {filename}")
        except ValueError:
            if not (online and repair):
                raise
            transport.quarantine(partial)
            if attempt:
                raise
            if transfer:
                transfer.update("repair")
            continue
        partial.rename(target)
        _archive_hash(target, item)
        return target


def _python_members(archive):
    # Ignore site-packages and all other files not part of the original build.
    cfg = TARGETS["cpython"]
    expected = set(cfg["files"])
    table = {}
    total = 0
    with tarfile.open(archive, mode="r:gz") as bundle:
        for entry in bundle:
            prefix = "python/"
            if not entry.name.startswith(prefix):
                continue
            rel = entry.name[len(prefix):]
            if rel not in expected:
                continue
            if not entry.isfile() or rel in table:
                raise ValueError(f"Unexpected CPython tar entry: {rel}")
            total += entry.size
            if total > cfg["lock"]["bytes"]:
                raise ValueError("CPython tar contents exceed the approved size")
            with bundle.extractfile(entry) as f:
                table[rel] = f.read()
    # The lock describes a uv installation. The standalone archive omits
    # these two files. Keep any supplied bytes for full group verification.
    table.setdefault("BUILD", META["cpython"]["version"].split("+")[1].encode("ascii"))
    table.setdefault("Lib/EXTERNALLY-MANAGED", (
        b"[externally-managed]\n"
        b"Error=This Python installation is managed by uv and should not be modified.\n"
    ))
    if set(table) != expected:
        raise ValueError(f"Missing CPython files: {sorted(expected-set(table))[:3]}")
    for rel in cfg["files"]:
        yield cfg["base"] + rel, table[rel]


def _zip_members(archive, group):
    cfg = TARGETS[group]
    selected = TARGETS[cfg.get("reuse", group)]["files"]
    expected = set(selected)
    table = {}
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if entry.is_dir():
                continue
            # llama releases can have one directory or be flat. Codeload
            # prefixes all paths with repo-commit. Never extract archive paths.
            name = entry.filename
            if group == LLAMA:
                rel = name.split("/")[-1]
            else:
                rel = name.partition("/")[2]
            if rel not in expected:
                continue
            if (rel in table or entry.file_size > cfg["lock"]["bytes"]
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError(f"Unexpected upstream ZIP entry: {rel}")
            table[rel] = entry
        if set(table) != expected:
            raise ValueError(f"Missing upstream files in {group}: {sorted(expected-set(table))[:3]}")
        for rel in selected:
            data = z.read(table[rel])
            if group in {"h3-comfy", "wan-comfy"} and b"\0" not in data:
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            yield cfg["base"] + rel, data


def _crt_members(crt):
    for name in _members(VC):
        yield name, _path(crt, name.split("/")[-1]).read_bytes()

def _system_vc():
    # Never copy or repackage Windows system libraries, run a separate setup
    # silently, downgrade an existing runtime or trust a file on PATH.
    guide = META["vc"]["source"]
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise RuntimeError("Requires Windows x64")
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise RuntimeError("Cannot identify the Windows system directory")
    system = Path(buf.value)
    shell = system / "WindowsPowerShell/v1.0/powershell.exe"
    names = sorted({name.split("/")[-1] for name in _members(VC)})
    if not all(re.fullmatch("[a-z0-9_]+[.]dll", x) for x in names):
        raise ValueError("Invalid VC file name")
    script = r"""
$ErrorActionPreference = 'Stop'
$directory = [Environment]::SystemDirectory
$result = foreach ($name in @('""" + "','".join(names) + r"""')) {
    $file = Get-Item -LiteralPath (Join-Path $directory $name)
    $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
    $v = $file.VersionInfo
    $v = [version]::new($v.FileMajorPart, $v.FileMinorPart, $v.FileBuildPart, $v.FilePrivatePart)
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)' -or
        $v.Major -ne 14 -or $v -lt [version]'14.44.35211.0') { throw $name }
    [PSCustomObject]@{file=$name;version=$v.ToString();sha256=(Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()}
}
ConvertTo-Json -Compress -InputObject @($result)
"""
    r = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                       stdin=subprocess.DEVNULL, capture_output=True, cwd=system,
                       env={**os.environ, "PSModulePath": str(shell.parent / "Modules")},
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=100)
    if r.returncode:
        raise RuntimeError(f"请先核查或安装 Microsoft VC++ x64 运行库，保留较新版本。{guide}")
    entries = json.loads(r.stdout)
    if [e["file"] for e in entries] != names:
        raise RuntimeError("Incomplete VC++ preflight")
    return {"strategy": "system-v14", "system": entries}


def _on_disk(root, group, transfer=None):
    checked = 0
    for name in _members(group):
        p = _path(root, name)
        if p.stat().st_size > TARGETS[group]["lock"]["bytes"]:
            raise ValueError(f"Oversize staged file: {name}")
        data = p.read_bytes()
        if transfer:
            checked += len(data)
            transfer.update("check", checked, TARGETS[group]["lock"]["bytes"])
        yield name, data


def _publish(root, group, rows, transfer=None, *, repair_root=None):
    # Verify all bytes in memory before writing any member. Only one group is
    # resident (~52 MB maximum). Never overwrite conflicting staged contents.
    total = TARGETS[group]["lock"]["bytes"]
    done = 0
    if transfer:
        transfer.update("unpack", done, total)
    checked = list(rows)
    _digest(checked, group)
    pending, damaged = [], []
    for name, data in checked:
        dest = _path(root, name)
        if dest.exists():
            if dest.stat().st_size != len(data) or dest.read_bytes() != data:
                if repair_root is None or not dest.is_file():
                    raise ValueError(f"Unexpected existing staged file: {name}")
                damaged.append(dest)
                pending.append((name, data))
                continue
            done += len(data)
            continue
        pending.append((name, data))
    # Discover conflicts anywhere in this group before materializing the first file.
    for dest in damaged:
        if transfer:
            transfer.update("repair")
        dest.rename(_path(repair_root, "damaged-" + uuid.uuid4().hex))
    for name, data in pending:
        dest = _path(root, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
        try:
            with temp:
                temp.write(data)
            # Windows rename fails if the destination was concurrently created.
            Path(temp.name).rename(dest)
        except BaseException:
            Path(temp.name).unlink(missing_ok=True)
            raise
        if transfer:
            done += len(data)
            transfer.update("unpack", done, total)


def prepare(root, downloads, *, online=False, crt=None, python_only=False, transfer=None,
            repair=False, verify_only=False):
    """Stage locked non-wheel files. Return measured results, never activate."""
    _check_lock()
    root, downloads = _directory(root), _directory(downloads)
    if root.is_relative_to(downloads) or downloads.is_relative_to(root):
        raise ValueError("Use separate staging and download directories")
    sources = {s["name"]: s for s in META["sources"]}
    sources["wan-comfy"] = sources["h3-comfy"]
    sources.update({"cpython": META["cpython"], LLAMA: META["llama"]})
    result = {}
    if not python_only and crt is None:
        # App-local VC copies (except the two signed, fixed CPython files)
        # would shadow system VC. Reject a stage containing such copies.
        if any(_path(root, name).exists() for name in _members(VC)):
            raise ValueError("App-local CRT conflicts with system-v14 mode")
        if transfer:
            transfer.begin(VC, 1, len(TARGETS))
        result[VC] = _system_vc()
    groups = ["cpython"] if python_only else list(TARGETS)
    for group in groups:
        if group in result:
            continue
        if transfer:
            transfer.begin(group, len(result) + 1, len(groups))
        try:
            result[group] = _digest(_on_disk(root, group, transfer), group)
            continue
        except FileNotFoundError:
            if verify_only:
                raise
        except ValueError:
            if not repair or verify_only:
                raise
        if group == VC:
            rows = _crt_members(_directory(crt))
        else:
            for attempt in range(2):
                path = _acquire(downloads, sources[group], online, transfer, repair=repair)
                try:
                    rows = list(_python_members(path) if group == "cpython" else _zip_members(path, group))
                    _digest(rows, group)
                    break
                except (ValueError, zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError, RuntimeError):
                    # Only the ZIP wrapper of a source checkout is unpinned. A differing
                    # projection from a SHA-pinned binary is a hard incompatibility.
                    if not (online and repair and "ref" in sources[group]):
                        raise
                    path.rename(_path(downloads, "damaged-" + uuid.uuid4().hex))
                    if attempt:
                        raise
                    if transfer:
                        transfer.update("repair")
        _publish(root, group, rows, transfer, repair_root=downloads if repair else None)
        result[group] = _digest(_on_disk(root, group, transfer), group)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--downloads", type=Path, required=True)
    p.add_argument("--online", action="store_true")
    p.add_argument("--python-only", action="store_true")
    p.add_argument("--repair", action="store_true", help="Recover only a locked inactive installer slot")
    p.add_argument("--crt", type=Path, help="Explicit, authorized local VS 2022 VC143.CRT directory")
    args = p.parse_args()
    results = retry_locked(lambda: prepare(**vars(args)))
    print(json.dumps(results, ensure_ascii=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
