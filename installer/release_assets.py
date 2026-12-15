"""Stream verified Windows media into GitHub-sized volumes without an intermediate full ZIP."""

import argparse
import bisect
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

if __package__:
    from . import build_release as build, verify_release as checks
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_release as build
    import verify_release as checks


PART_SIZE = 1900 * 1024**2
BUFFER = 4 * 1024**2
ZIP_NAME = build.RELEASE + ".zip"
SCRIPTS = ("Restore-Zip.cmd", "Restore-Zip.ps1")
EXTRAS = {"INSTALL.md", "SHA256SUMS.txt", "volumes.json", *SCRIPTS}


class Volumes:
    """Unseekable ZIP output. In planning mode hash the exact byte stream and discard its bytes."""

    def __init__(self, folder, limit=PART_SIZE):
        if not 0 < limit < 2**31:
            raise ValueError("Invalid part size")
        self.folder, self.limit = folder, limit
        self.parts, self.stream = [], None
        self.total, self.length = hashlib.sha256(), 0
        self.count = 0

    def flush(self):
        if self.stream:
            self.stream.flush()

    def close_part(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        if self.count:
            self.parts.append(dict(file=self.name, bytes=self.count, sha256=self.piece.hexdigest()))
            self.count = 0

    def write(self, data):
        view = memoryview(data)
        while view:
            if not self.count:
                if len(self.parts) + len(EXTRAS) >= 1000:
                    raise ValueError("Too many attachments for one GitHub release")
                self.name = f"{ZIP_NAME}.{len(self.parts) + 1:03}"
                self.piece = hashlib.sha256()
                if self.folder:
                    self.stream = (self.folder / self.name).open("xb")
            block = view[:self.limit - self.count]
            if self.stream:
                self.stream.write(block)
            self.total.update(block)
            self.piece.update(block)
            self.length += len(block)
            self.count += len(block)
            view = view[len(block):]
            if self.count == self.limit:
                self.close_part()
        return len(data)

    def manifest(self):
        return dict(schema=1, file=ZIP_NAME, bytes=self.length, sha256=self.total.hexdigest(), parts=self.parts)


def stream_bundle(files, hashes, target=None, limit=PART_SIZE):
    """Use fixed ZIP headers so a plan and a later build of unchanged inputs have identical SHA-256."""
    sink = Volumes(target, limit)
    try:
        with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for name, path in sorted(files.items()):
                info = zipfile.ZipInfo(build.RELEASE + "/" + name, (2026, 12, 13, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                info.file_size = path.stat().st_size
                sha = hashlib.sha256()
                with path.open("rb") as src, archive.open(info, "w") as dest:
                    while chunk := src.read(BUFFER):
                        sha.update(chunk)
                        dest.write(chunk)
                checks.require(sha.hexdigest() == hashes[name], "Input changed during packaging: " + name)
    finally:
        sink.close_part()
    return sink.manifest()


class Joined(io.RawIOBase):
    """A seekable view of the slices for zipfile, without restoring a second copy of the media."""

    def __init__(self, paths):
        self.files, self.ends, self.pos = [], [], 0
        try:
            for path in paths:
                self.files.append(path.open("rb"))
                self.ends.append((self.ends[-1] if self.ends else 0) + path.stat().st_size)
        except Exception:
            self.close()
            raise

    def close(self):
        for stream in self.files:
            stream.close()
        super().close()

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        pos = (0, self.pos, self.ends[-1])[whence] + offset
        if pos < 0:
            raise ValueError("Seek outside volume set")
        self.pos = pos
        return pos

    def readinto(self, buf):
        i = bisect.bisect_right(self.ends, self.pos)
        if i == len(self.ends):
            return 0
        stream = self.files[i]
        stream.seek(self.pos - (self.ends[i - 1] if i else 0))
        n = stream.readinto(buf)
        self.pos += n
        return n


def verify_parts(folder, manifest, hashes):
    checks.require(manifest["schema"] == 1 and manifest["file"] == ZIP_NAME, "Unsupported volume manifest")
    paths, whole, total = [], hashlib.sha256(), 0
    for i, part in enumerate(manifest["parts"], 1):
        checks.require(part["file"] == f"{ZIP_NAME}.{i:03}" and 0 < part["bytes"] < 2**31, "Invalid volume")
        path = folder / part["file"]
        checks.require(path.stat().st_size == part["bytes"], "Invalid size: " + path.name)
        piece = hashlib.sha256()
        with path.open("rb") as src:
            while chunk := src.read(BUFFER):
                piece.update(chunk)
                whole.update(chunk)
                total += len(chunk)
        checks.require(piece.hexdigest() == part["sha256"], "Invalid SHA-256: " + path.name)
        paths.append(path)
    checks.require(paths and whole.hexdigest() == manifest["sha256"] and total == manifest["bytes"],
                   "Combined ZIP digest or size mismatch")
    with io.BufferedReader(Joined(paths), BUFFER) as combined, zipfile.ZipFile(combined) as archive:
        checks.check_update(None, archive, None, hashes)


def create(directory, runtime=None, output=None):
    runtime = runtime or directory / "runtime.zip"
    verified = checks.verify(directory, runtime=runtime)
    hashes = verified["media_sha256"]
    checks.require(set(hashes) == build.MEDIA_FILES | {"runtime.zip"}, "Unexpected release inputs")
    files = {name: runtime if name == "runtime.zip" else directory / name for name in hashes}
    metadata = {k: verified[k] for k in ("version", "channel", "source_commit", "manifest_sha256",
                                        "fresh_install_bytes_with_reserve")}
    if output is None:
        return dict(**metadata, written=False, volumes=stream_bundle(files, hashes))
    if output.exists() or output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Choose a fresh output directory outside the release media")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Reserve space for the stored bytes, ZIP headers, checksums and user instructions.
    required = sum(p.stat().st_size for p in files.values()) + 2 * 1024**2
    if shutil.disk_usage(output.parent).free < required:
        raise OSError(f"Insufficient output space, need at least {required} bytes")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".volumes-") as temp:
        stage = Path(temp) / "assets"
        stage.mkdir()
        record = stream_bundle(files, hashes, stage)
        (stage / "volumes.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        with zipfile.ZipFile(directory / "app.zip") as app:
            for name in SCRIPTS:
                payload = app.read("tools/restore-volumes/" + name)
                (stage / name).write_bytes(payload)
            (stage / "INSTALL.md").write_bytes(app.read("installer/INSTALL.md"))
        verify_parts(stage, json.loads((stage / "volumes.json").read_bytes()), hashes)
        checksums = {entry["file"]: entry["sha256"] for entry in record["parts"]}
        checksums.update({name: build.sha256(stage / name) for name in EXTRAS - {"SHA256SUMS.txt"}})
        (stage / "SHA256SUMS.txt").write_text("".join(f"{sha}  {name}\n" for name, sha in sorted(checksums.items())),
                                              encoding="utf-8", newline="\n")
        checks.require({p.name for p in stage.iterdir()} == set(checksums) | {"SHA256SUMS.txt"},
                       "Untracked volume attachments")
        if output.exists():
            raise FileExistsError(output)
        stage.rename(output)
    return dict(**metadata, written=True, combined_zip_verified=True, volumes=record,
                attachments_sha256=checksums | {"SHA256SUMS.txt": build.sha256(output / "SHA256SUMS.txt")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--runtime", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="New directory for verified release attachments")
    mode.add_argument("--plan-only", action="store_true", help="Compute hashes without writing volumes")
    args = parser.parse_args()
    print(json.dumps(create(args.directory, args.runtime, args.output), indent=2))
