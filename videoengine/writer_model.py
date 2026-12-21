"""Text-only model profiles. The trial is not part of the install/download plan."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path


@dataclass(frozen=True)
class Writer:
    name: str
    alias: str
    source: str
    revision: str
    size: int
    sha256: str

    @property
    def filename(self):
        return self.name + "-Q4_K_M.gguf"


DEFAULT = Writer(
    "Qwen3-4B", "videoengine-qwen3-4b", "Qwen/Qwen3-4B-GGUF",
    "bc640142c66e1fdd12af0bd68f40445458f3869b", 2497280256,
    "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5")
# Verified against the signed file revision and Git LFS pointer. Apache-2.0
# for both Qwen/Qwen3.5-4B and this conversion. Evaluation only. No mmproj.
TARGET = Writer(
    "Qwen3.5-4B", "videoengine-qwen35-4b", "unsloth/Qwen3.5-4B-GGUF",
    "720bb031aae5488eae5d6a78768e6d826662b2ae", 2740937888,
    "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4")


def prompt(writer, messages):
    """Tool-free, text-only, non-thinking equivalent of each GGUF template."""
    turns = []
    for message in messages:
        role = message["role"]
        content = message["content"]
        if writer == TARGET:
            # Qwen3.5 chat_template.jinja trims rendered text. All assistant
            # turns are history, before the current (final) user query.
            content = content.strip()
        if role == "assistant" and "</think>" in content:
            content = content.rsplit("</think>", 1)[1].lstrip("\n")
        turns.append(f"<|im_start|>{role}\n{content}<|im_end|>\n")
    if writer == TARGET and (not messages or messages[-1]["role"] != "user"):
        raise ValueError("文字模型需要最后一条创作者指令。")
    return "".join(turns) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"


def _checked_size_and_digest(path, writer):
    if not path.is_file() or path.stat().st_size != writer.size:
        raise ValueError(f"{writer.filename} 缺失或大小不符。")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != writer.sha256:
            raise ValueError(f"{writer.filename} SHA-256 不符。")


def verify_trial(cache, writer):
    """Read-only. Verify pinned binaries and weight before any trial socket or process."""
    if writer not in (DEFAULT, TARGET):
        raise ValueError("未登记的文字模型。")
    # Developer-only trial. The shipped application doesn't need installer sources.
    root = Path(__file__).resolve().parents[1] / "installer"
    origins = json.loads((root / "direct" / "origins.json").read_bytes())
    name = "llama-b12669"
    group = origins["targets"][name]
    lock = json.loads((root / "build_runtime.lock.json").read_bytes())["groups"][name]
    if group["base"] != "step3/text/runtime/" or group["lock"] != lock:
        raise ValueError("文字运行组件清单不一致。")
    h = hashlib.sha256()
    size = 0
    for filename in sorted(group["files"]):
        path = cache / "runtime" / filename
        size += path.stat().st_size
        with path.open("rb") as f:
            h.update((group["base"] + filename).encode() + b"\0" + hashlib.file_digest(f, "sha256").digest())
    if lock != dict(files=len(group["files"]), bytes=size, sha256=h.hexdigest()):
        raise ValueError("文字运行组件与锁定的 b12669 不符。")
    _checked_size_and_digest(cache / writer.filename, writer)
    return lock
