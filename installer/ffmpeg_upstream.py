"""Install the two media tools and their notices from the original, pinned Gyan ZIP."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import zipfile

# This directory is part of app.zip and the installer invokes Python with -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from download import checked_path, valid


def files_ready(root, outputs):
    return root is not None and all(valid(checked_path(root, item["path"]), item) for item in outputs)


def _link_installed(source, scratch, root, source_root):
    # Explicit opt-in from the installer after owner and activation checks.
    # Never link files taken from arbitrary media, read-only files or junctions.
    if (source_root.name != "cache" or root.name != "cache"
            or root.parent.parent.name != "versions"
            or source_root.parent.parent != root.parent.parent or root == source_root):
        return False
    try:
        attrs = getattr(source.stat(), "st_file_attributes", 0)
        if attrs & (stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return False
        if source.resolve() != source.absolute() or root.resolve() != root.absolute():
            return False
        os.link(source, scratch)
        return True
    except OSError:
        return False


def setup(root, manifest, verify_only=False, source_root=None, *, share_installed=False):
    outputs = manifest["installed_files"]
    if files_ready(root, outputs):
        return True
    if verify_only:
        return False
    root.mkdir(parents=True, exist_ok=True)
    use_installed_copy = files_ready(source_root, outputs)
    # Stage every requested member before modifying the installed files. Retrying
    # an interrupted rename repairs the installation; concurrent readers always
    # see a complete, verified binary at each path.
    with ExitStack() as stack:
        staging = stack.enter_context(tempfile.TemporaryDirectory(prefix="ffmpeg-stage-", dir=root))
        if not use_installed_copy:
            archive = manifest["files"][0]
            path = checked_path(root, archive["path"])
            if not valid(path, archive):
                raise ValueError("FFmpeg 安装档案缺失或校验失败，请从安装器继续下载。")
            bundle = stack.enter_context(zipfile.ZipFile(path))
            names = bundle.namelist()
        staged = []
        for index, item in enumerate(outputs):
            dest = checked_path(root, item["path"])
            if valid(dest, item):
                continue
            member = item["member"]
            scratch = Path(staging) / str(index)
            if use_installed_copy:
                original = checked_path(source_root, item["path"])
                if share_installed and _link_installed(original, scratch, root, source_root):
                    if not valid(scratch, item):
                        raise ValueError(f"FFmpeg 共享文件校验失败：{member}")
                    staged.append((scratch, dest))
                    continue
                reader = original.open("rb")
            else:
                if names.count(member) != 1 or bundle.getinfo(member).file_size != item["bytes"]:
                    raise ValueError(f"FFmpeg 安装档案的文件清单不符：{member}")
                reader = bundle.open(member)
            with reader as source, scratch.open("xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
            if not valid(scratch, item):
                raise ValueError(f"FFmpeg 文件校验失败：{member}")
            staged.append((scratch, dest))
        for scratch, dest in staged:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(scratch, dest)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--share-installed", action="store_true")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--verify-only", action="store_true")
    checks.add_argument("--source-ready", action="store_true")
    args = parser.parse_args()
    spec = json.loads(Path(__file__).with_name("ffmpeg-upstream.json").read_text(encoding="utf-8"))
    try:
        if args.source_ready:
            return 0 if files_ready(args.source_root, spec["installed_files"]) else 1
        if setup(args.root.resolve(), spec, args.verify_only, args.source_root, share_installed=args.share_installed):
            print("FFmpeg 8.1.1 和 ffprobe 已核验。")
            return 0
        print("FFmpeg 尚未就绪。")
        return 1
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
