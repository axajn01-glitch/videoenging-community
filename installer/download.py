"""Install the exact VIDEOENGINE weights, or estimate remaining bytes without downloading."""
import argparse
import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


RANGE_BYTES = 32 * 1024**2
BUFFER_BYTES = 1024**2
MODEL_MANIFEST_SHA256 = "5beeeff365c9555d477d4b7ee6c03871c8bca0cffdb95dd1da2afcf9bf3e6cf2"
RANGE_INDEX_SHA256 = "1138a18409871f2d67fe365bde6a99223506c3f6caa6e901225f0d3f941e8566"
MODEL_BLOCK = 16 * 1024**2
PROBE_BYTES = 256 * 1024
MEASURES = ("http_response_bytes", "download_written_bytes", "copied_bytes", "hardlinked_bytes",
            "already_installed_bytes", "partial_reused_bytes", "newly_installed_bytes")


def utc():
    return datetime.now(timezone.utc).isoformat()


class DownloadPaused(Exception):
    pass


def source_roots(value):
    if value is None:
        return []
    if isinstance(value, (str, Path)):
        value = [value]
    return list(dict.fromkeys(Path(p).resolve() for p in value))


class TransferReceipt:
    def __init__(self, path, root, source_root, manifest, pause_file=None):
        self.path = path
        self.pause_file = pause_file
        self.last_update = 0.0
        self.started = time.monotonic()
        sources = [str(p) for p in source_roots(source_root)]
        self.data = dict(schema=1, status="running", started_utc=utc(), root=str(root.resolve()),
                         source_root=sources[0] if sources else None, source_roots=sources, files=[])
        if manifest:
            self.data.update(manifest=manifest.name, manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
        self.data["measurement"] = ("http_response_bytes counts response bodies read by this process, including "
                                    "failed attempts, excluding HTTP/TLS headers. Write counters include retries. "
                                    "A running receipt is a checkpoint, a finished receipt contains the final counters.")

    def check_pause(self):
        if self.pause_file is not None and self.pause_file.is_file():
            raise DownloadPaused("安装已暂停。重新安装到同一目录即可从保存的下载位置继续。")

    def save(self, force=True):
        if self.path is None or (not force and time.monotonic() - self.last_update < 3):
            return
        self.data["totals"] = {key: sum(f[key] for f in self.data["files"]) for key in MEASURES}
        self.data["checkpoint_utc"] = utc()
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.path)
        self.last_update = time.monotonic()

    def __enter__(self):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Reserve this run's receipt exclusively; a retry must keep prior evidence.
            self.path.touch(exist_ok=False)
            self.save()
        return self

    def file(self, item):
        entry = dict(path=item["path"], expected_bytes=item["bytes"], sha256=item["sha256"],
                     status="running", http_requests=0, transient_errors=0, checksum_errors=0)
        entry.update(dict.fromkeys(MEASURES, 0))
        self.data["files"].append(entry)
        self.save()
        return entry

    def __exit__(self, error_type, exc, _traceback):
        status = "paused" if isinstance(exc, DownloadPaused) else ("failed" if exc else "completed")
        self.data.update(status=status, finished_utc=utc(),
                         elapsed_seconds=round(time.monotonic() - self.started, 3))
        if exc:
            self.data["error"] = f"{error_type.__name__}: {exc}"
            if self.data["files"] and self.data["files"][-1]["status"] == "running":
                self.data["files"][-1]["status"] = status
        self.save()


def read_manifest(path):
    raw_manifest = path.read_bytes()
    manifest = json.loads(raw_manifest.decode("utf-8-sig"))
    if manifest.get("schema") != 1 or not manifest.get("files"):
        raise ValueError("模型清单无法识别。")
    destinations = set()
    for item in manifest["files"]:
        raw = item["path"]
        name = PurePosixPath(raw)
        windows = PureWindowsPath(raw)
        if (not name.parts or name.is_absolute() or windows.drive or "\\" in raw or ":" in raw
                or name.as_posix() != raw or ".." in name.parts
                or any(PureWindowsPath(s).is_reserved() or s.endswith((".", " ")) for s in name.parts)
                or raw.casefold() in destinations):
            raise ValueError(f"模型清单目标路径无效：{raw}")
        destinations.add(raw.casefold())
        urls = [item["url"], *item.get("mirrors", [])]
        if (not isinstance(item["bytes"], int) or item["bytes"] <= 0
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])
                or any(urlsplit(url).scheme != "https" for url in urls)):
            raise ValueError(f"模型大小、哈希或下载地址无效：{raw}")
    # Plain inputs such as FFmpeg use the regular sequential transfer. Only the
    # locked model manifest is eligible for the independently pinned range index.
    manifest_sha = hashlib.sha256(raw_manifest).hexdigest()
    if manifest_sha == MODEL_MANIFEST_SHA256 or path.resolve() == Path(__file__).with_name("models.json").resolve():
        attach_ranges(manifest["files"], manifest_sha, Path(__file__).with_name("download_ranges.json"))
    return manifest["files"]


def attach_ranges(items, manifest_sha, index_path):
    # Read-only data from the 07-C.2 transfer tests, with no dependency on its
    # patch launcher, installation layout, interpreter or script fingerprints.
    raw = index_path.read_bytes()
    if manifest_sha != MODEL_MANIFEST_SHA256 or hashlib.sha256(raw).hexdigest() != RANGE_INDEX_SHA256:
        raise ValueError("模型清单与分段校验表指纹不符，请使用匹配的完整安装包。")
    index = json.loads(raw)
    if (index["schema"] != 1 or index["manifest_sha256"] != manifest_sha
            or index["block_bytes"] != MODEL_BLOCK or index["sample_bytes"] != PROBE_BYTES
            or set(index["files"]) != {item["sha256"] for item in items}):
        raise ValueError("模型分段校验表版本不匹配。")
    for item in items:
        record = index["files"][item["sha256"]]
        checks = base64.b64decode(record["blocks_sha256_128_b64"], validate=True)
        if len(checks) != 16 * ((item["bytes"] + MODEL_BLOCK - 1) // MODEL_BLOCK):
            raise ValueError("模型分段校验表长度错误。")
        item["_ranges"] = dict(checks=checks, sample=record["sample_sha256"], modelscope=record["modelscope"])


def checked_path(root, relative):
    target = root / relative
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"模型路径超出安装目录：{relative}")
    return target


def valid(path, item):
    if not path.is_file() or path.stat().st_size != item["bytes"]:
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == item["sha256"]


def progress(message):
    print(message, flush=True)


def supports_source_link(source, destination_directory):
    # Probe the actual source file and installation volume. This also detects
    # read-only media, FAT/exFAT and permissions that st_dev alone cannot see.
    parent = destination_directory
    while not parent.exists() and parent.parent != parent:
        parent = parent.parent
    try:
        if getattr(source.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
            return False
        with tempfile.TemporaryDirectory(dir=parent, prefix=".ve-link-check-") as probe:
            os.link(source, Path(probe) / "probe")
        return True
    except OSError:
        return False


def preferred_source(sources, name, dest, item):
    # Defer hashing copy-only media until every possible hard link is ruled out.
    copies = []
    for parent in sources:
        candidate = checked_path(parent, name)
        if (candidate.resolve() == dest.resolve() or not candidate.is_file()
                or candidate.stat().st_size != item["bytes"]):
            continue
        if not supports_source_link(candidate, dest.parent):
            copies.append(candidate)
        elif valid(candidate, item):
            return candidate, True
    return next((candidate for candidate in copies if valid(candidate, item)), None), False


def inspect(root, items, source_root=None, report=None):
    plan = dict(total_bytes=0, installed_bytes=0, source_bytes=0, partial_bytes=0,
                linkable_bytes=0, remaining_download_bytes=0, required_additional_bytes=0, files=[])
    sources = source_roots(source_root)
    for item in items:
        name, size = item["path"], item["bytes"]
        dest = checked_path(root, name)
        part = checked_path(root, name + ".part")
        source = None
        if report:
            report(f"核对模型 {dest.name}")
        plan["total_bytes"] += size
        partial = part.stat().st_size if part.is_file() else 0
        if partial >= size and (partial != size or not valid(part, item)):
            partial = 0
        linkable = False
        if valid(dest, item):
            status = "installed"
            plan["installed_bytes"] += size
        elif partial == size:
            status = "partial"
            plan["partial_bytes"] += size
        else:
            source, linkable = preferred_source(sources, name, dest, item)
            if source is None:
                status = "download"
                plan["partial_bytes"] += partial
                plan["remaining_download_bytes"] += size - partial
                plan["required_additional_bytes"] += size - partial
            else:
                status = "source"
                plan["source_bytes"] += size
                if linkable:
                    plan["linkable_bytes"] += size
                else:
                    # The existing download must survive any failed copy.
                    plan["required_additional_bytes"] += size
        plan["files"].append(dict(path=name, status=status, partial_bytes=partial, linkable=linkable,
                                  source=str(source) if source else None))
    return plan


@contextmanager
def installation_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with checked_path(root, ".model-install.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise OSError("另一安装程序正在核验或下载模型。") from exc
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
        # The OS releases the lock when the handle closes, including after a crash.


def https_host(url):
    address = urlsplit(url)
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.password is not None or address.port not in (None, 443)):
        raise ValueError("下载源或重定向并非受支持的 HTTPS 地址。")
    return address.hostname


class TLSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        https_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ModelTransfer:
    """Bounded range workers. Only the caller writes, in increasing offset order."""

    def __init__(self, item, journal, stats, open_url, report, sleep, upstream_only):
        self.item = item
        self.ranges = item["_ranges"]
        self.journal, self.stats = journal, stats
        self.open_url, self.report, self.sleep = open_url, report, sleep
        self.sources = [item["url"]]
        if not upstream_only:
            self.sources = list(dict.fromkeys(filter(None, [
                self.ranges["modelscope"], *item.get("mirrors", []), item["url"]])))
        self.lock = threading.Lock()
        self.rank_lock = threading.Lock()
        self.stop = threading.Event()
        self.penalty = dict.fromkeys(self.sources, 0)
        self.ranked = False
        stats.update(range_index_sha256=RANGE_INDEX_SHA256, probes=[], source_bytes={},
                     verified_blocks=0, range_errors=0)

    def check(self):
        if self.stop.is_set():
            raise DownloadPaused("本轮分段传输已停止。")
        self.journal.check_pause()

    def read(self, url, start, length, timeout):
        self.check()
        host = https_host(url)
        end = start + length - 1
        if host in ("huggingface.co", "hf-mirror.com"):
            url += ("&" if "?" in url else "?") + f"ve-range={start}-{end}"
        request = Request(url, headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity",
                                        "User-Agent": "VIDEOENGINE-Installer/1"})
        with self.lock:
            self.stats["http_requests"] += 1
        opener = build_opener(TLSRedirect()).open if self.open_url is urlopen else self.open_url
        with opener(request, timeout=timeout) as response:
            server = https_host(getattr(response, "url", url))
            headers = response.headers
            if (response.status != 206 or headers.get("Content-Encoding", "identity").lower() != "identity"
                    or headers.get("Content-Range", "").lower() != f"bytes {start}-{end}/{self.item['bytes']}"
                    or int(headers.get("Content-Length", length)) != length):
                raise ValueError("下载源未精确响应请求范围。")
            data = bytearray()
            try:
                while len(data) < length:
                    self.check()
                    chunk = response.read(min(BUFFER_BYTES, length - len(data)))
                    if not chunk:
                        raise OSError("下载分段提前结束。")
                    data.extend(chunk)
                data.extend(response.read(1))
                if len(data) != length:
                    raise ValueError("下载分段超长。")
            except http.client.IncompleteRead as exc:
                data.extend(exc.partial)
                raise
            finally:
                with self.lock:
                    counts = self.stats["source_bytes"]
                    counts[server] = counts.get(server, 0) + len(data)
                    self.stats["http_response_bytes"] += len(data)
                    self.stats["last_source_host"] = host
            return data

    def probe(self, url):
        started = time.monotonic()
        host = https_host(url)
        try:
            data = self.read(url, 0, min(PROBE_BYTES, self.item["bytes"]), 35)
            if hashlib.sha256(data).hexdigest() != self.ranges["sample"]:
                raise ValueError("测速样本与已验证文件不符。")
            elapsed = max(0.001, time.monotonic() - started)
            return dict(host=host, ok=True, seconds=round(elapsed, 3),
                        mib_s=round(len(data) / 2**20 / elapsed, 4))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return dict(host=host, ok=False, error=type(exc).__name__)

    def rank(self):
        # Delay even a small speed probe until a missing block actually needs the network.
        with self.rank_lock:
            if self.ranked:
                return
            if len(self.sources) > 1:
                with ThreadPoolExecutor(max_workers=3) as probes:
                    results = list(probes.map(self.probe, self.sources))
                bonus = {"modelscope.cn": 1.6, "hf-mirror.com": 1.15}

                def score(pair):
                    result = pair[1]
                    return (not result["ok"], result.get("seconds", 0) / bonus.get(result["host"], 1))

                self.sources = [url for url, _ in sorted(zip(self.sources, results), key=score)]
                with self.lock:
                    self.stats["probes"] = results
            self.ranked = True
            self.report("开始分段下载，优先尝试 " + https_host(self.sources[0]))

    def block(self, number, part, local):
        self.check()
        start = number * MODEL_BLOCK
        length = min(MODEL_BLOCK, self.item["bytes"] - start)
        digest = self.ranges["checks"][number * 16:(number + 1) * 16]
        prefix = b""
        for path in (part, *local):
            try:
                if path.stat().st_size <= start:
                    continue
                with path.open("rb") as source:
                    source.seek(start)
                    data = source.read(length)
            except OSError:
                if path == part:
                    raise
                continue
            if len(data) == length and hashlib.sha256(data).digest()[:16] == digest:
                return (None, length, 0) if path == part else (data, 0, length)
            if path == part and len(data) < length:
                prefix = data
        self.rank()
        count = len(self.sources)
        attempts = max(4, 2 * count)
        tried = set()
        for turn in range(attempts):
            self.check()
            if len(tried) == count:
                tried.clear()
            with self.lock:
                url = min((s for s in self.sources if s not in tried), key=self.penalty.get)
            tried.add(url)
            try:
                data = bytearray(prefix)
                step = length if turn < count else min(length, 4 * 1024**2)
                while len(data) < length:
                    data.extend(self.read(url, start + len(data), min(step, length - len(data)), 60))
                if hashlib.sha256(data).digest()[:16] != digest:
                    prefix = b""  # A partial legacy block may itself be corrupt.
                    raise ValueError("分段校验失败。")
                with self.lock:
                    self.penalty[url] = max(0, self.penalty[url] - 1)
                return data, len(prefix), 0
            except (OSError, http.client.HTTPException, ValueError) as exc:
                with self.lock:
                    self.penalty[url] += 4
                    self.stats["range_errors"] += 1
                    self.stats["transient_errors"] += 1
                if turn + 1 == attempts:
                    raise OSError(f"分段 {number + 1} 下载失败，已保留断点。请稍后重试。") from exc
                self.report(f"分段 {number + 1} 在 {https_host(url)} 传输异常，正在重试。")
                if turn >= count - 1:
                    self.sleep(min(8, 2 ** (turn // count)))

    def run(self, dest, part, sources):
        size = self.item["bytes"]
        if not part.exists():
            part.touch(exist_ok=False)
        if part.stat().st_size > size:
            raise ValueError(f"{part.name} 大于锁定模型，请保留现场并核对安装目录。")
        local = [dest] if dest.is_file() else []
        for root in sources:
            for suffix in ("", ".part"):
                candidate = checked_path(root, self.item["path"] + suffix)
                if candidate != part and candidate.is_file() and candidate.stat().st_size <= size:
                    local.append(candidate)
        # Keep the ordinary .part layout. No sparse holes, part directories or
        # second full-size assembly file. Uncommitted ranges stay in memory.
        count = (size + MODEL_BLOCK - 1) // MODEL_BLOCK
        pending = deque()
        with ThreadPoolExecutor(max_workers=4) as pool:
            try:
                for i in range(count):
                    while len(pending) < 4 and i + len(pending) < count:
                        pending.append(pool.submit(self.block, i + len(pending), part, local))
                    data, reused, copied = pending.popleft().result()
                    self.check()
                    if data is not None:
                        with part.open("r+b", buffering=0) as output:
                            output.seek(i * MODEL_BLOCK + reused)
                            tail = memoryview(data)[reused:]
                            if output.write(tail) != len(tail):
                                raise OSError("分段写入不完整，请检查可用空间。")
                            os.fsync(output.fileno())
                            del tail
                    with self.lock:
                        self.stats["verified_blocks"] += 1
                        self.stats["partial_reused_bytes"] += reused
                        self.stats["copied_bytes"] += copied
                        if data is not None:
                            self.stats["download_written_bytes"] += len(data) - reused - copied
                        self.journal.save(force=False)
                    del data
                    if i == 0 or (i + 1) % 8 == 0 or i + 1 == count:
                        self.report(f"{dest.name} 已核验 {i + 1}/{count} 段")
            finally:
                self.stop.set()
        if not valid(part, self.item):
            self.stats["checksum_errors"] += 1
            raise ValueError(f"{dest.name} 完整 SHA-256 校验失败，保留断点供下次逐段修复。")
        self.journal.check_pause()
        os.replace(part, dest)


def fetch_range(item, source_url, part, start, open_url, block_size, journal, stats):
    size = item["bytes"]
    end = min(size, start + block_size) - 1
    # HF signs byte ranges on its CDN. Give each distinct range a distinct cache key.
    separator = "&" if "?" in source_url else "?"
    url = source_url + separator + f"ve-range={start}-{end}"
    req = Request(url, headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity",
                                "User-Agent": "VIDEOENGINE-Installer/1"})
    stats["http_requests"] += 1
    stats["last_source_host"] = urlsplit(source_url).netloc
    https_host(url)
    opener = build_opener(TLSRedirect()).open if open_url is urlopen else open_url
    with opener(req, timeout=90) as response:
        https_host(getattr(response, "url", url))
        encoding = response.headers.get("Content-Encoding", "identity")
        if encoding.lower() != "identity":
            raise ValueError("下载源返回了压缩的字节范围。")
        if response.status == 206:
            expected = f"bytes {start}-{end}/{size}"
            if response.headers.get("Content-Range", "").lower() != expected:
                raise ValueError("下载源返回的范围或文件总大小与清单不符。")
        elif response.status == 200:
            # A server without Range support must match the existing prefix
            # before we append. A failed response must never truncate a resume.
            start, end = 0, size - 1
        else:
            raise OSError(f"下载返回 HTTP {response.status}")
        count = end - start + 1
        length = response.headers.get("Content-Length")
        if length is not None and int(length) != count:
            raise ValueError("下载源返回的长度与锁定大小不符。")
        if response.status == 200 and part.is_file():
            with part.open("rb") as prefix:
                while saved := prefix.read(BUFFER_BYTES):
                    journal.check_pause()
                    data = response.read(len(saved))
                    stats["http_response_bytes"] += len(data)
                    if data != saved:
                        raise ValueError("完整响应不匹配已有下载断点。")
                    start += len(saved)
                    count -= len(saved)
        with part.open("ab" if start else "wb") as output:
            if output.tell() != start:
                raise OSError("下载断点已改变。")
            while count:
                journal.check_pause()
                try:
                    data = response.read(min(BUFFER_BYTES, count))
                except http.client.IncompleteRead as exc:
                    stats["http_response_bytes"] += len(exc.partial)
                    raise
                if not data:
                    raise OSError("网络传输提前结束，已保存下载进度。")
                stats["http_response_bytes"] += len(data)
                stats["download_written_bytes"] += output.write(data)
                journal.save(force=False)
                count -= len(data)
            extra = response.read(1)
            stats["http_response_bytes"] += len(extra)
            if extra:
                raise ValueError("下载源返回了超出请求范围的数据。")


def install_remote(item, dest, part, journal, stats, open_url=urlopen, block_size=RANGE_BYTES,
                   report=progress, sleep=time.sleep, local_roots=(), upstream_only=False):
    size = item["bytes"]
    if part.is_symlink() or (part.exists() and part.stat().st_nlink > 1):
        raise ValueError("下载断点是共享文件，已停止写入。请核对安装位置。")
    if part.is_file() and valid(part, item):
        journal.check_pause()
        stats["partial_reused_bytes"] = size
        os.replace(part, dest)
        return
    if "_ranges" in item:
        return ModelTransfer(item, journal, stats, open_url, report, sleep, upstream_only).run(
            dest, part, () if upstream_only else local_roots)
    sources = [item["url"]] if upstream_only else [item["url"], *item.get("mirrors", [])]
    server = 0
    retry_limit = max(4, len(sources) * 2)
    if part.exists() and part.stat().st_size > size:
        raise ValueError(f"{part.name} 大于锁定文件，请保留现场并核对安装目录。")
    stats["partial_reused_bytes"] = part.stat().st_size if part.exists() else 0
    last_report, failures, hash_errors = 0.0, 0, 0
    while True:
        journal.check_pause()
        received = part.stat().st_size if part.exists() else 0
        if received == size:
            if valid(part, item):
                os.replace(part, dest)
                return
            part.unlink()
            hash_errors += 1
            stats["checksum_errors"] = hash_errors
            stats["partial_reused_bytes"] = 0
            if hash_errors >= 2:
                raise ValueError(f"两次 SHA-256 校验均失败：{dest.name}")
            server = (server + 1) % len(sources)
            report(f"{dest.name} 的 SHA-256 不符，重新获取此文件。")
            continue
        try:
            fetch_range(item, sources[server], part, received, open_url, block_size, journal, stats)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            failures += 1
            stats["transient_errors"] += 1
            journal.save()
            if failures >= retry_limit:
                raise OSError(f"{dest.name} 暂停下载。再次运行安装程序可继续。{exc}") from exc
            server = (server + 1) % len(sources)
            host = urlsplit(sources[server]).netloc
            report(f"{dest.name} 连接异常，将从 {host} 续传（{failures}/{retry_limit-1}）。{exc}")
            sleep(2 ** (failures - 1))
            continue
        failures = 0
        if time.monotonic() - last_report >= 1 or part.stat().st_size == size:
            report(f"下载 {dest.name}　{part.stat().st_size / 2**30:.2f} / {size / 2**30:.2f} GiB")
            last_report = time.monotonic()


def install(root, items, source_root=None, report=progress, receipt=None, manifest=None, pause_file=None,
            upstream_only=False, **transfer):
    if upstream_only:
        source_root = None
    with TransferReceipt(receipt, root, source_root, manifest, pause_file) as journal, installation_lock(root):
        journal.check_pause()
        plan = inspect(root, items, source_root, report)
        for item, entry in zip(items, plan["files"]):
            journal.check_pause()
            stats = journal.file(item)
            if entry["status"] == "installed":
                stats.update(status="verified", already_installed_bytes=item["bytes"])
                journal.save()
                continue
            dest = checked_path(root, item["path"])
            part = checked_path(root, item["path"] + ".part")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if entry["status"] == "source":
                source = Path(entry["source"])
                stats["source"] = str(source)
                with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".ve-") as scratch:
                    staged = Path(scratch) / "local"
                    if entry["linkable"]:
                        try:
                            os.link(source, staged)
                        except OSError as exc:
                            # A copy was not budgeted. A new plan can account for one.
                            raise OSError(f"无法继续硬链接 {source.name}，请重新检查可用空间后重试。") from exc
                        stats["hardlinked_bytes"] = item["bytes"]
                    else:
                        try:
                            shutil.copyfile(source, staged)
                        finally:
                            stats["copied_bytes"] = staged.stat().st_size if staged.exists() else 0
                    if not valid(staged, item):
                        raise ValueError(f"本地来源在安装过程中发生变化：{source.name}")
                    journal.check_pause()
                    os.replace(staged, dest)
                part.unlink(missing_ok=True)
            else:
                install_remote(item, dest, part, journal, stats, report=report, local_roots=source_roots(source_root),
                               upstream_only=upstream_only, **transfer)
            stats.update(status="verified", newly_installed_bytes=item["bytes"])
            journal.save()
            report(f"已校验 {dest.name}")
        journal.check_pause()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("models.json"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, action="append")
    parser.add_argument("--upstream-only", action="store_true", help="Do not use mirrors or external caches.")
    parser.add_argument("--receipt", type=Path, help="Write the measured transfer receipt to a new path.")
    parser.add_argument("--pause-file", type=Path, help="Pause transfers when this session marker exists.")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    items = read_manifest(args.manifest)
    if args.plan:
        print(json.dumps(inspect(args.root, items, None if args.upstream_only else args.source_root), ensure_ascii=False))
    else:
        install(args.root, items, args.source_root, receipt=args.receipt, manifest=args.manifest,
                pause_file=args.pause_file, upstream_only=args.upstream_only)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except DownloadPaused as error:
        print(error, file=sys.stderr, flush=True)
        sys.exit(3)
    except (OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr, flush=True)
        sys.exit(1)
