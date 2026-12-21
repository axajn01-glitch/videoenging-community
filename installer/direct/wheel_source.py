"""Install the 75 locked Windows CPython 3.11 distributions without running pip or wheel code.

Caller owns the installation lock, staging tree, free-space checks and activation.
Only use on a new, private staging tree. Existing installed groups are never merged.
The JSON lock and this module must ship in the authenticated application payload.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

LOCK = Path(__file__).with_name("wheels.lock.json")
LOCK_SHA256 = "8dc2d71dddc31964f021b9d77aa11cd156058792a7a9f3a1c01abc759e566069"
CHUNK = 1024 * 1024
HOSTS = {"files.pythonhosted.org", "download-r2.pytorch.org", "download.pytorch.org"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _safe(name):
    # Never let a ZIP name introduce an alternate stream, traversal or Windows device.
    for part in name.split("/"):
        _require(part and not part.endswith((" ", ".")) and
                 not re.search(r'[\\:*?"<>|\x00-\x1f]', part) and
                 not re.fullmatch(r"(?i)(?:aux|nul|prn|con|conin\$|conout\$|(?:lpt|com)[0-9¹²³])",
                                  part.split(".")[0].rstrip(" ")), f"Unsafe wheel member {name!r}")
    return name


def _normal(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _require(not stat.S_ISLNK(info.st_mode) and
             not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             f"Link or reparse point: {path}")
    return info


def _mkdir(root):
    info = _normal(root)
    if info is not None:
        _require(stat.S_ISDIR(info.st_mode), f"Directory expected: {root}")
    else:
        _mkdir(root.parent)
        root.mkdir()


def _inside(root, rel):
    path = root
    parts = _safe(rel).split("/")
    for part in parts[:-1]:
        path /= part
        _mkdir(path)
    target = path / parts[-1]
    _require(_normal(target) is None, f"Staging target already exists: {target}")
    return target


def _filename(url):
    uri = urllib.parse.urlsplit(url)
    _require(uri.scheme == "https" and uri.netloc in HOSTS and not (uri.query or uri.fragment),
             "Only official HTTPS wheel hosts are allowed")
    name = urllib.parse.unquote(uri.path.split("/")[-1])
    _require(re.fullmatch(r"[a-zA-Z0-9_.+-]+\.whl", name), "Invalid wheel filename")
    return name


def read_lock():
    raw = LOCK.read_bytes().replace(b"\r\n", b"\n")
    _require(hashlib.sha256(raw).hexdigest() == LOCK_SHA256, "Unexpected wheel lock hash")
    data = json.loads(raw)
    _require(data["format"] == 1 and len(data["wheels"]) == 75, "Invalid wheel lock")
    for wheel in data["wheels"]:
        _filename(wheel["url"])
    return data


def _digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


class _Official(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _filename(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Six short delays, then one retry per minute. The GUI can pause while waiting.
RETRY_SECONDS = (1, 2, 4, 8, 15, 30) + (60,) * 9
SEGMENT = 32 * CHUNK


class SlowTransfer(ConnectionError):
    pass


def _retry_download(exc, name, attempt, transfer, alternative=False):
    # Fail closed on certificate/redirect issues, protocol mismatches and local I/O.
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        transient = exc.code in (408, 429, 500, 502, 503, 504) or (
            alternative and exc.code in (403, 404, 410))
    elif isinstance(exc, urllib.error.URLError):
        transient = not isinstance(exc.reason, ssl.SSLCertVerificationError)
    else:
        transient = isinstance(exc, (http.client.IncompleteRead, ConnectionError,
                                     TimeoutError, ssl.SSLEOFError))
    if not transient:
        raise exc
    if attempt >= len(RETRY_SECONDS):
        raise OSError(f"运行组件 {name} 下载中断，已尝试 {attempt + 1} 次。请在网络恢复后从原位置继续。") from None
    if transfer:
        transfer.update("retry")
    for _ in range(RETRY_SECONDS[attempt]):
        if transfer:
            transfer.check_pause()
        time.sleep(1)
    if transfer:
        transfer.check_pause()


def _blocks(response, block_size):
    while True:
        try:
            block = response.read(block_size)
        except http.client.IncompleteRead as exc:
            # Only complete HTTP chunks exposed by CPython are resumable.
            if isinstance(exc.partial, bytes) and 0 < len(exc.partial) <= block_size:
                yield exc.partial
            raise
        if not block:
            break
        yield block


def _receive(response, part, offset, expected, limit, block_size, transfer, *, total=0, monitor=True):
    # A 200 response starts at zero. Keep an existing prefix only while it
    # matches the new response byte for byte, even across repeated disconnects.
    replay = not offset and part.exists()
    mode = "ab" if offset else "r+b" if replay else "xb"
    with part.open(mode) as out:
        if transfer:
            transfer.update("download", offset, total)
        start, stamp = offset, time.monotonic()
        for block in _blocks(response, block_size):
            _require(offset + len(block) <= (expected or limit), "Excess upstream data")
            if replay and out.read(len(block)) != block:
                out.seek(offset)
                out.truncate()
                replay = False
            if not replay:
                out.write(block)
            offset += len(block)
            if transfer:
                transfer.update("download", offset, total, len(block))
                transfer.check_pause()
            elapsed = time.monotonic() - stamp
            if monitor and elapsed >= 30 and offset != expected:
                if (offset - start) < 65536 * elapsed:
                    raise SlowTransfer("Slow upstream")
                start, stamp = offset, time.monotonic()
        if not offset or (expected and offset != expected):
            raise ConnectionError("Short upstream download")
        if replay:
            out.truncate(offset)


def _request_asset(url, part, opener, validate, limit, transfer, *, known=0, segment=0,
                   restart=False, monitor=True):
    """Sequential bounded HTTP Range requests. An ignored Range replaces the whole file."""
    info = _normal(part)
    if info is not None:
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"Unsafe partial file: {part}")
    offset = info.st_size if info and not restart else 0
    _require(offset <= limit, "Oversized partial download")
    while True:
        if transfer:
            transfer.check_pause()
        headers = {"Accept-Encoding": "identity", "User-Agent": "videoenging-direct-setup/1"}
        if segment or offset:
            end = str(offset + segment - 1) if segment else ""
            headers["Range"] = f"bytes={offset}-{end}"
        validate(url)
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=45) as resp:
            validate(resp.geturl())
            _require(resp.headers.get("Content-Encoding", "identity").lower() == "identity",
                     "Unexpected Content-Encoding")
            length = resp.headers.get("Content-Length")
            if length is not None:
                _require(re.fullmatch("[0-9]+", length) and 0 < int(length) <= limit,
                         "Invalid Range or Content-Length")
                length = int(length)
            if resp.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range", ""))
                _require(match and (offset or segment) and int(match[1]) == offset,
                         "Mismatched HTTP range (Range start)")
                expected, total = int(match[2]) + 1, int(match[3])
                _require(offset < expected == (min(total, offset + segment) if segment else total)
                         and total <= limit and (not known or known == total),
                         "Mismatched HTTP range (Range end)")
                _require(length is None or length == expected - offset, "Mismatched HTTP range size (Range)")
            elif resp.status == 200:
                offset = 0
                _require(not known or not length or known == length, "Unexpected Range or Content-Length")
                total = expected = known or length or 0
            else:
                raise ValueError(f"Unexpected Range response: {resp.status}")
            _receive(resp, part, offset, expected, limit, CHUNK // 8, transfer, total=total, monitor=monitor)
        if expected == total:
            return
        offset, known = expected, total


def _acquire_bytes(urls, part, opener, validate, limit, transfer, *, known=0, segment=0,
                   checksum=None):
    restart, monitor = False, True
    for attempt in range(len(RETRY_SECONDS) + 1):
        try:
            _request_asset(urls[attempt % len(urls)], part, opener, validate, limit, transfer,
                           known=known, segment=segment, restart=restart, monitor=monitor)
            return
        except (OSError, http.client.IncompleteRead) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 416 and not restart:
                # Explicitly restart without a Range header. Never concatenate a full response.
                exc.close()
                if checksum and _normal(part) and _digest(part) == checksum:
                    return
                restart, segment = True, 0
                exc = ConnectionError("Range rejected")
            elif isinstance(exc, SlowTransfer):
                # Reconnect once on low speed. A slow but working connection must be able to finish.
                monitor = False
                if not restart and segment:
                    segment = 4 * CHUNK
            else:
                restart = False
            _retry_download(exc, part.name, attempt, transfer, len(urls) > 1)
            if known and _normal(part) and part.stat().st_size == known:
                return  # The caller verifies the pinned SHA-256 before promoting the file.


def _sources(wheel):
    url = wheel["url"]
    _filename(url)
    addresses = [url]
    parsed = urllib.parse.urlsplit(url)
    # The lock names both the official PyTorch index and its R2 download host.
    # Use the identical path on the index host, never a third-party mirror.
    if (parsed.netloc == "download-r2.pytorch.org" and
            wheel.get("index", "").startswith("https://download.pytorch.org/whl/")):
        addresses.append(parsed._replace(netloc="download.pytorch.org").geturl())
    return addresses


def _probe_sources(wheels, downloads, opener, transfer):
    """Sample one missing file per provider. Successful reads only rank hosts, never qualify content."""
    ranking = {}
    for wheel in wheels:
        host = urllib.parse.urlsplit(wheel["url"]).netloc
        if host in ranking:
            continue
        if (_normal(downloads / _filename(wheel["url"])) or
                _normal(downloads / (wheel["sha256"] + ".part"))):
            continue
        if transfer:
            transfer.begin(host, 1, 1)
        scores = {}
        for url in _sources(wheel):
            if transfer:
                transfer.check_pause()
                transfer.update("probe")
            req = urllib.request.Request(url, headers={"Accept-Encoding": "identity", "Range": "bytes=0-65535"})
            start = time.monotonic()
            try:
                with opener.open(req, timeout=10) as response:
                    _filename(response.geturl())
                    data = response.read(65536)
                    if data and response.status in (200, 206):
                        scores[urllib.parse.urlsplit(url).netloc] = len(data) / max(.001, time.monotonic() - start)
                        if transfer:
                            transfer.update("probe", received=len(data))
            except urllib.error.HTTPError as exc:
                exc.close()
            except (OSError, http.client.IncompleteRead):
                pass
        # Unavailable probes may mean the server does not implement short ranges.
        # Try that provider first, using normal resumable requests with backoff.
        ranking[host] = scores
    return ranking


def _transfer(wheel, part, opener, transfer=None, *, restart=False):
    _request_asset(wheel["url"], part, opener, _filename, wheel["bytes"] + (128 << 20),
                   transfer, restart=restart)


def quarantine(path):
    import uuid
    info = _normal(path)
    _require(info and stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Unsafe damaged archive")
    path.rename(path.with_name("damaged-" + uuid.uuid4().hex))


def _fetch(wheel, folder, offline, opener, transfer=None, ranking=None):
    name = _filename(wheel["url"])
    path = folder / name
    part = folder / (wheel["sha256"] + ".part")
    if (info := _normal(path)) is not None:
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Unsafe wheel cache")
        if _digest(path) == wheel["sha256"]:
            return path
        _require(not offline, f"Check or remove mismatched cached wheel: {name}")
        if transfer:
            transfer.update("repair")
        quarantine(path)
    limit = wheel["bytes"] + (128 << 20)
    info = _normal(part)
    if info is not None:
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Unsafe partial download")
        if _digest(part) == wheel["sha256"]:
            part.rename(path)
            return path
        if not offline and info.st_size > limit:
            quarantine(part)
    if offline:
        raise FileNotFoundError(f"Missing offline wheel: {name}")
    _mkdir(folder)
    urls = _sources(wheel)
    scores = (ranking or {}).get(urllib.parse.urlsplit(wheel["url"]).netloc, {})
    urls.sort(key=lambda url: scores.get(urllib.parse.urlsplit(url).netloc, 0), reverse=True)
    for attempt in range(2):
        _acquire_bytes(urls, part, opener, _filename, limit, transfer, checksum=wheel["sha256"],
                       segment=SEGMENT if wheel["bytes"] >= SEGMENT else 0)
        if transfer:
            transfer.update("check")
        if _digest(part) == wheel["sha256"]:
            _require(_normal(path) is None, "A second wheel writer is active")
            part.rename(path)
            return path
        quarantine(part)
        if transfer:
            transfer.update("repair")
        urls.reverse()
    raise ValueError(f"Downloaded wheel failed SHA-256: {name}")


def _csv_bytes(rows):
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows(sorted(tuple(r) for r in rows))
    return out.getvalue().encode("utf-8")


def _map_name(name, wheel):
    name = _safe(name.replace("\\", "/"))
    if name.startswith(wheel["dist_info"].removesuffix(".dist-info") + ".data/"):
        _, kind, rest = name.split("/", 2)
        if (wheel["name"], kind, rest) == ("sympy", "data", "share/man/man1/isympy.1"):
            # Excluded by the original builder, never materialized outside the target.
            return None
        _require(kind in ("platlib", "purelib"), f"Unexpected wheel data scheme: {name}")
        return rest
    if wheel["name"] == "torch" and name == "torch/lib/nvperf_host.dll":
        return None  # NVIDIA profiler was not part of the qualified runtime.
    return name


def _plan(archive, wheel):
    # Match the exact canonical installed RECORD before writing any wheel file.
    entries = {}
    seen = set()
    for member in archive.infolist():
        name = member.filename.replace("\\", "/")
        _require(member.orig_filename.replace("\\", "/") == name and
                 stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR),
                 "Invalid or linked wheel entry")
        if member.is_dir():
            _safe(name[:-1])
            continue
        path = _map_name(name, wheel)
        if path is None:
            continue
        _require(path.casefold() not in seen, f"Duplicate wheel member: {path}")
        seen.add(path.casefold())
        entries[path] = member
    record = wheel["dist_info"] + "/RECORD"
    _require(len(entries) == wheel["files"] and record in entries and
             entries[record].file_size <= wheel["record_bytes"] * 2 + 4096,
             f"Wheel file set differs: {wheel['name']}")
    rows = list(wheel["references"])
    content = {}
    raw = archive.read(entries[record])
    for name, checksum, size in csv.reader(io.StringIO(raw.decode("utf-8"), newline="")):
        path = _map_name(name, wheel)
        if path is None:
            continue
        _require(path in entries and path not in content, f"Unlisted or duplicate RECORD row: {name}")
        marker = path.replace("/", "\\") if wheel["backslash"] else path
        if path == record:
            _require(not checksum and not size, "Malformed wheel RECORD self-reference")
            content[path] = (entries[path], bytes.fromhex(wheel["record_sha256"]))
        else:
            _require(re.fullmatch(r"sha256=[a-zA-Z0-9_-]{43}", checksum) and
                     size == str(entries[path].file_size), f"Missing or inconsistent RECORD: {name}")
            digest = base64.urlsafe_b64decode(checksum[7:] + "=")
            content[path] = (entries[path], digest)
        rows.append((marker, checksum, size))
    installed = _csv_bytes(rows)
    _require(content.keys() == entries.keys() and
             hashlib.sha256(installed).hexdigest() == wheel["record_sha256"] and
             content[wheel["dist_info"] + "/METADATA"][1].hex() == wheel["metadata_sha256"],
             f"Wheel is not the qualified build: {wheel['name']}")
    del content[record]
    return content, record, installed


def _extract(archive, wheel, root, transfer=None):
    done = 0
    if transfer:
        transfer.update("unpack", done, wheel["bytes"])
    content, record, installed = _plan(archive, wheel)
    hashes = {}
    for path, (member, expected) in content.items():
        target = _inside(root, path)
        actual = hashlib.sha256()
        with archive.open(member) as src, target.open("xb") as out:
            while block := src.read(CHUNK):
                actual.update(block)
                out.write(block)
                if transfer:
                    done += len(block)
                    transfer.update("unpack", done, wheel["bytes"])
        _require(actual.digest() == expected, f"Invalid wheel member SHA-256: {path}")
        hashes[path] = (expected, member.file_size)
    with _inside(root, record).open("xb") as out:
        out.write(installed)
    if transfer:
        transfer.update("unpack", done + len(installed), wheel["bytes"])
    hashes[record] = (hashlib.sha256(installed).digest(), len(installed))
    return hashes


class GroupMismatch(ValueError):
    pass


def _verify(hashes, group):
    summary = hashlib.sha256()
    total = 0
    for rel, (digest, size) in sorted(hashes.items()):
        summary.update((group["root"] + "/" + rel).encode() + b"\0" + digest)
        total += size
    check = {"files": len(hashes), "bytes": total, "sha256": summary.hexdigest()}
    if not all(group[key] == value for key, value in check.items()):
        raise GroupMismatch(f"Unqualified runtime group {group['root']}")
    return check


def _check_outputs(root, expected):
    # Validate the installed set as well as per-member streaming hashes.
    pending = set(expected)
    directories = [root]
    while directories:
        folder = directories.pop()
        for item in folder.iterdir():
            info = _normal(item)
            if stat.S_ISDIR(info.st_mode):
                directories.append(item)
                continue
            path = item.relative_to(root).as_posix()
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                     path in pending and info.st_size == expected[path][1],
                     f"Unexpected or changed installed wheel member: {item}")
            pending.remove(path)
    _require(not pending, "Missing installed wheel files")


def install_wheels(cache: Path, downloads: Path, *, offline=False, report=print, transfer=None, selected=None):
    """Stage all three wheel groups. Caller must discard the staging tree on any error."""
    cache = Path(cache).absolute()
    downloads = Path(downloads).absolute()
    _require(not downloads.is_relative_to(cache) and not cache.is_relative_to(downloads),
             "Wheel downloads and staging tree must be separate")
    data = read_lock()
    groups = {key: spec for key, spec in data["groups"].items() if selected is None or key in selected}
    wheels = [wheel for wheel in data["wheels"] if wheel["group"] in groups]
    for base in (cache, downloads):
        for part in reversed(base.parents):
            _normal(part)
        _normal(base)
    _mkdir(cache)
    if not offline or downloads.exists():
        _mkdir(downloads)
    targets = {}
    for key, group in groups.items():
        root = cache
        for component in _safe(group["root"]).split("/"):
            root = root / component
            _mkdir(root)
        _require(not any(root.iterdir()), f"Refusing to merge with existing files: {root}")
        targets[key] = root
    opener = urllib.request.build_opener(_Official())
    all_hashes = {key: {} for key in groups}
    ranking = {} if offline else _probe_sources(wheels, downloads, opener, transfer)
    wheels.sort(key=lambda w: bool(ranking.get(urllib.parse.urlsplit(w["url"]).netloc, True)))
    for number, wheel in enumerate(wheels, 1):
        group = wheel["group"]
        report(f"{number}/{len(wheels)}  {wheel['name']} {wheel['version']}")
        if transfer:
            transfer.begin(wheel["name"] + " " + wheel["version"], number, len(wheels))
        path = _fetch(wheel, downloads, offline, opener, transfer, ranking)
        with zipfile.ZipFile(path) as archive:
            hashes = _extract(archive, wheel, targets[group], transfer)
        all_hashes[group].update(hashes)
    for index, (key, root) in enumerate(targets.items(), 1):
        if transfer:
            transfer.begin(key, index, len(targets))
        _check_outputs(root, all_hashes[key])
    return {k: _verify(all_hashes[k], descriptor) for k, descriptor in groups.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path, help="New private runtime staging cache")
    parser.add_argument("--downloads", required=True, type=Path, help="Private wheel-only cache folder")
    parser.add_argument("--offline", action="store_true", help="Require already downloaded local files")
    args = parser.parse_args()
    print(json.dumps(install_wheels(args.cache, args.downloads, offline=args.offline), indent=2))


if __name__ == "__main__":
    main()
