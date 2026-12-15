"""Create or restore a small Windows direct-media ZIP offline.

Supply digests from a trusted release channel. A delta is a transport encoding,
never an installation script. Run verify_delivery.py on the restored ZIP and
paired notices before distribution. No archive member is extracted to disk.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import zipfile
import zlib


MAX_MEDIA = 32 * 1024 * 1024
MIN_BLOCK = 512
MAX_RECORDS = MAX_MEDIA // MIN_BLOCK + 1
MAGIC = b"VEDIFF01"
HEADER = struct.Struct("<8s32s32sI")  # magic, base digest, target digest, target size
RECORD = struct.Struct("<II")  # base offset or LITERAL, byte count
LITERAL = 0xffffffff
MAX_DELTA = HEADER.size + MAX_MEDIA + MAX_RECORDS * RECORD.size
ROOT = "VIDEOENGINE-Windows-x64/"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verified(path, digest, limit, label):
    require(re.fullmatch("[0-9a-fA-F]{64}", digest), f"Invalid {label} SHA-256")
    require(path.is_file() and 0 < path.stat().st_size <= limit, f"Invalid {label} size")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    require(len(data) <= limit and sha(data) == digest.lower(), f"Wrong {label} SHA-256")
    return data


def check_media(data):
    # Bound central-directory allocation before opening the ZIP. Read only the
    # small manifest. The release verifier checks the complete application.
    require(0 < len(data) <= MAX_MEDIA and data.startswith(b"PK\x03\x04")
            and data.count(b"PK\x01\x02") <= 2048, "Expected small Windows ZIP")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        require(len(set(n.casefold() for n in names)) == len(names)
                and all(i.filename == i.orig_filename and i.filename.startswith(ROOT)
                        and ":" not in i.filename and "\\" not in i.filename
                        and all(s and s == s.strip(" .") for s in i.filename.rstrip("/").split("/"))
                        and not stat.S_ISLNK(i.external_attr >> 16) for i in z.infolist())
                and all(ROOT + n in names for n in
                        ("manifest.json", "runtime-plan.json", "app.zip", "Setup.exe")),
                "Unexpected Windows media layout")
        info = z.getinfo(ROOT + "manifest.json")
        require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < info.file_size <= 65536 and info.compress_size <= 65536,
                "Unsupported manifest")
        with z.open(info) as f:
            manifest = json.loads(f.read(65537).decode("utf-8-sig"))
    require(isinstance(manifest, dict)
            and re.fullmatch(r"direct\.[1-9][0-9]*", str(manifest.get("delivery_revision")))
            and isinstance(manifest.get("packages"), list)
            and any(isinstance(p, dict) and p.get("role") == "runtime"
                    and p.get("format") == "direct-v1" and p.get("file") == "runtime-plan.json"
                    for p in manifest["packages"]), "Expected direct-v1 media")


def blocks(data):
    # ZIP entry boundaries and sparse byte anchors keep matching after inserts.
    # The minimum length also bounds metadata for highly repetitive input.
    start = 0
    for match in re.finditer(rb"PK\x03\x04|PK\x01\x02|\x00[\x00-\x0f]", data):
        stop = match.start()
        if stop - start >= MIN_BLOCK:
            yield start, data[start:stop]
            start = stop
    yield start, data[start:]


def encode(base, target):
    lookup = {block: offset for offset, block in blocks(base)}
    delta = bytearray(HEADER.pack(MAGIC, hashlib.sha256(base).digest(),
                                  hashlib.sha256(target).digest(), len(target)))
    for _, block in blocks(target):
        offset = lookup.get(block, LITERAL)
        delta.extend(RECORD.pack(offset, len(block)))
        if offset == LITERAL:
            delta.extend(block)
    return delta


def restore(base, delta, target_sha256):
    require(HEADER.size <= len(delta) <= MAX_DELTA, "Invalid delta size")
    magic, old, new, size = HEADER.unpack_from(delta)
    require(magic == MAGIC and old.hex() == sha(base) and new.hex() == target_sha256.lower(),
            "Wrong delta, base or target")
    require(0 < size <= MAX_MEDIA, "Invalid restored size")
    target = bytearray()
    pos = HEADER.size
    count = 0
    while pos < len(delta):
        count += 1
        require(count <= MAX_RECORDS and pos + RECORD.size <= len(delta), "Invalid delta record")
        offset, length = RECORD.unpack_from(delta, pos)
        pos += RECORD.size
        require(0 < length <= size - len(target), "Invalid record length")
        if offset == LITERAL:
            require(length <= len(delta) - pos, "Truncated literal")
            target.extend(delta[pos:pos + length])
            pos += length
        else:
            require(length <= len(base) - offset, "Copy outside base ZIP")
            target.extend(base[offset:offset + length])
    require(len(target) == size and sha(target) == new.hex(), "Restored ZIP SHA-256 mismatch")
    return target


def publish(path, data):
    # Write and verify a sibling first. Both publication methods fail if
    # another process creates the destination while we are writing.
    reserved = os.path.isreserved(path) if hasattr(os.path, "isreserved") else path.is_reserved()
    require(not os.path.lexists(path) and ":" not in path.name and not reserved,
            "Output must be a new file")
    spool = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(spool.name)
    try:
        with spool as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            require(hashlib.file_digest(f, "sha256").hexdigest() == sha(data), "Write failed")
        if os.name == "nt":
            os.rename(tmp, path)
        else:
            os.link(tmp, path)
            tmp.unlink()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "apply"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--base", required=True, type=Path)
        cmd.add_argument("--base-sha256", required=True)
        cmd.add_argument("--target-sha256", required=True)
        cmd.add_argument("--output", required=True, type=Path)
        if name == "create":
            cmd.add_argument("--target", required=True, type=Path)
        else:
            cmd.add_argument("--delta", required=True, type=Path)
            cmd.add_argument("--delta-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        base = verified(args.base, args.base_sha256, MAX_MEDIA, "base")
        check_media(base)
        if args.command == "create":
            target = verified(args.target, args.target_sha256, MAX_MEDIA, "target")
            check_media(target)
            delta = encode(base, target)
            require(restore(base, delta, args.target_sha256) == target, "Delta round trip failed")
            publish(args.output, delta)
        else:
            delta = verified(args.delta, args.delta_sha256, MAX_DELTA, "delta")
            target = restore(base, delta, args.target_sha256)
            check_media(target)
            publish(args.output, target)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(base_sha256=sha(base), target_sha256=sha(target), delta_sha256=sha(delta),
                          base_bytes=len(base), target_bytes=len(target), delta_bytes=len(delta))))


if __name__ == "__main__":
    main()
