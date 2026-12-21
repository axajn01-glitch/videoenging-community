"""Local publishing assistance for a specific, already exported film."""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory


AI_DISCLOSURE = "本作品含 AI 生成内容"
CREATOR = "https://creator.douyin.com/"
UPLOAD = "https://creator.douyin.com/creator-micro/content/upload"
LABELS = {"video": "视频", "cover": "封面", "title_file": "标题"}
EXTENSIONS = {"video": {".mp4"}, "cover": {".jpg", ".jpeg", ".png", ".webp"}, "title_file": {".txt"}}


def project_path(home, project, relative):
    """Only workspace-relative records, never paths supplied by an HTTP caller."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", project) or not isinstance(relative, str) or not relative:
        raise ValueError("素材位置无效。")
    name = PureWindowsPath(relative)
    if name.anchor or not name.parts or any(
        part == ".." or ":" in part or part.endswith((" ", ".")) or "\0" in part or
        re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part, re.I) for part in name.parts
    ):
        raise ValueError("素材位置超出项目目录。")
    path = home
    # Reject redirected directories *before* descending, including Windows junctions.
    for part in ("projects", project, *name.parts):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("素材路径包含重定向，无法确认文件归属。")
    if path.resolve() != path:
        raise ValueError("素材实际位置与项目登记不符。")
    return path


@dataclass(frozen=True)
class Export:
    project: str
    job: str
    version: int
    paths: dict
    hashes: dict
    script: str


def _synopsis(script, outline):
    # Use the selected production's own text, never the project's current
    # (possibly newer) outline or an English camera prompt.
    for text in (script, outline):
        if not isinstance(text, str):
            continue
        lines = []
        for line in text.splitlines():
            line = re.sub(r"^(?:第?[一二三四五六七八九十0-9]+[镜场]|镜头\s*\d+)\s*[：:，,、.\s]*", "", line.strip())
            if re.search(r"[\u4e00-\u9fff]", line) and not re.search(r"(?:[a-zA-Z]+\s+){4}", line):
                lines.append(line)
        if lines:
            return " ".join(lines)
    return ""


def bind(db, project, message, payload, versions, workspace, *, allow_preview=False):
    """Resolve against the original completed job, even after another edit is selected."""
    if not isinstance(payload, dict):
        raise ValueError("导出记录不完整，请核对作品版本。")
    job = payload.get("job")
    version = next((v for v in versions if v["job"] == job), None)
    if not version:
        raise ValueError("找不到本次导出对应的已完成影片。")
    row = db.execute(
        """SELECT m.payload,j.plan,json_extract(j.snapshot,'$.outline') FROM messages m JOIN jobs j ON j.project=m.project
           AND j.id=json_extract(m.payload,'$.job') WHERE m.project=? AND m.id<? AND m.role='assistant'
           AND m.kind='video' AND j.id=? AND j.state='complete'""", (project, message, job)
    ).fetchone()
    if not row:
        raise ValueError("未找到原影片版本，请核对导出记录。")
    film = json.loads(row[0])
    keys = ("video",) if allow_preview and version["mode"] != "rough_cut" and "cover" not in film else LABELS
    paths, hashes = {}, {}
    for key in keys:
        item = film.get(key)
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or payload.get(key) != item:
            raise ValueError(f"{LABELS[key]}记录缺失或与本次导出不符。")
        asset = db.execute("SELECT path,sha256 FROM assets WHERE id=? AND project=? AND kind=?",
                           (item.get("id"), project, key)).fetchone()
        if not asset or not asset[1] or asset[1] != item.get("sha256"):
            raise ValueError(f"{LABELS[key]}与登记版本不一致。")
        paths[key], hashes[key] = asset
    # Older exports predate receipts. They must still match the job and every file.
    if "export_receipt" in payload:
        receipt = payload["export_receipt"]
        expected = dict(project_id=project, workspace_id=workspace, job=job,
                        film_version=version["number"], sha256=hashes, produced_with=film.get("production"))
        if not isinstance(receipt, dict) or any(receipt.get(k) != value for k, value in expected.items()):
            raise ValueError("导出回执与作品、工作区或版本不符。")
    plan = json.loads(row[1] or "{}")
    script = plan.get("script") if isinstance(plan, dict) else None
    return Export(project, job, version["number"], paths, hashes, _synopsis(script, row[2]))


def _verify(path, key, sha):
    if path.suffix.lower() not in EXTENSIONS[key]:
        raise ValueError(f"{LABELS[key]}扩展名与导出类型不符。")
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"{LABELS[key]}文件缺失或为空，请检查工作区和导出目录。")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError(f"{LABELS[key]}文件已变更，无法确认导出版本。")


def _files(home, export, *, save):
    originals = {}
    for key, relative in export.paths.items():
        path = project_path(home, export.project, relative)
        _verify(path, key, export.hashes[key])
        originals[key] = path
    if len(originals) == 1:
        return originals, False
    # Each immutable version has one optional, reusable export folder. Never
    # overwrite files the user may have changed, even on a repeated save.
    relative = f"发布素材/第{export.version}版-{export.hashes['video'][:12]}"
    folder = project_path(home, export.project, relative)
    names = {"video": "视频.mp4", "cover": "封面" + originals["cover"].suffix.lower(), "title_file": "标题.txt"}
    if not folder.exists():
        if not save:
            return originals, False
        folder.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder.parent, prefix=".saving-") as tmp:
            for key, name in names.items():
                copy = Path(tmp) / name
                shutil.copyfile(originals[key], copy)
                _verify(copy, key, export.hashes[key])
            Path(tmp).rename(folder)
    copies = {}
    for key, name in names.items():
        path = project_path(home, export.project, relative + "/" + name)
        try:
            _verify(path, key, export.hashes[key])
        except ValueError as exc:
            raise ValueError(f"另存的{LABELS[key]}缺失或已修改。请先移走另存文件夹再试，原件已保留。") from exc
        copies[key] = path
    return copies, True


def _probe(path):
    tool = shutil.which("ffprobe")
    if not tool:
        raise ValueError("未找到本地 ffprobe，暂时无法核对视频规格。")
    result = subprocess.run(
        [tool, "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
         "-show_entries", "format=format_name,duration:format_tags=major_brand,comment:stream=codec_name,codec_type,width,height",
         "-of", "json", str(path)], capture_output=True, check=True, timeout=12,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    info = json.loads(result.stdout)
    fmt = info["format"]
    duration = float(fmt["duration"])
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if not math.isfinite(duration) or duration <= 0 or min(video["width"], video["height"]) <= 0:
        raise ValueError("文件缺少有效时长或尺寸。")
    if "mp4" not in fmt["format_name"].split(",") or fmt.get("tags", {}).get("major_brand", "").strip() == "qt":
        raise ValueError("文件容器与导出的 MP4 格式不符。")
    # A missing tag on a legacy export is advisory. Never alter the file or its receipt.
    disclosed = fmt.get("tags", {}).get("comment") == AI_DISCLOSURE
    warnings = []
    if not disclosed:
        warnings.append("未检测到本工作台的 AI 声明注释，原文件保持不变。公开分享时仍须显著标注 AI 生成内容。")
    if not audio:
        warnings.append("未检测到音轨，请确认是否需要无声影片。")
    if result.stderr.strip():
        warnings.append("读取媒体时出现错误，请在投稿前检查播放是否完整。")
    return dict(format="MP4", width=video["width"], height=video["height"], duration=duration,
                video_codec=video["codec_name"], audio_tracks=len(audio),
                audio_codec=", ".join(s.get("codec_name", "未知") for s in audio),
                bytes=path.stat().st_size, ai_disclosure=disclosed, warnings=warnings)


def _draft(title, script):
    synopsis = " ".join(script.split())
    if len(synopsis) > 150:
        synopsis = synopsis[:150].rstrip() + "…"
    description = f"《{title}》" + (synopsis or "，一部使用 AI 制作的短片。")
    tags = []
    for label, words in (("海边", "海边|海滩|沙滩|海岸|海浪"), ("日落", "夕阳|日落|黄昏|晚霞"),
                         ("旅行", "旅行|旅途|车站|火车|列车"), ("城市生活", "城市|地铁|街头"),
                         ("咖啡时光", "咖啡"), ("自然风光", "山间|山林|草原|森林")):
        if re.search(words, title + " " + synopsis):
            tags.append(label)
    subject = "".join(re.findall(r"\w", title))[:18]
    if subject and subject not in tags:
        tags.insert(0, subject)
    return description, " ".join("#" + tag for tag in dict.fromkeys([*tags[:3], "AI短片"]))


def assist(home, export, action):
    """Run file I/O off the web loop. No shell command or link comes from the request."""
    paths, copied = _files(home, export, save=action == "save-copy")
    folder = paths["video"].parent
    if action.startswith("open-"):
        upload = action == "open-upload"
        target = str(folder) if action == "open-folder" else UPLOAD if upload else CREATOR
        os.startfile(target)
        if upload:
            return dict(dispatched=True, target="upload")
        return dict(dispatched=True)
    if paths["title_file"].stat().st_size > 65536:
        raise ValueError("标题文件异常，请检查导出版本。")
    title = " ".join(paths["title_file"].read_text(encoding="utf-8-sig").splitlines()).strip()
    if not title:
        raise ValueError("导出标题为空。")
    description, topics = _draft(title, export.script)
    result = dict(version=export.version, job=export.job, folder=str(folder), copied=copied,
                  paths={k: str(p) for k, p in paths.items()}, title=title, description=description, topics=topics)
    if action != "paths":
        try:
            result["media"] = _probe(paths["video"])
        except subprocess.TimeoutExpired:
            result.update(media=None, media_error="读取规格超时，请稍后再试。")
        except (ValueError, KeyError, TypeError, StopIteration, OSError, subprocess.CalledProcessError):
            result.update(media=None, media_error="无法读取 MP4 规格，请检查影片和本地 ffprobe。")
    return result
