"""Runtime selection for the independent Step 07-B candidate, without importing torch."""

import json
import os
from pathlib import Path
import re


COMPAT = "compat6-cu128"
COMPAT_SPECS = ((384, 512, 22), (288, 384, 22))


def enabled():
    return os.environ.get("VIDEOENGINE_PROFILE") == COMPAT


def torch_version():
    return "2.10.0+cu128" if enabled() else "2.10.0+cu130"


def torch_paths(deployment, extra_packages=()):
    # The private interpreter already has cu128. Ming still needs its own kitchen.
    paths = tuple(extra_packages)
    return paths if enabled() else (*paths, deployment / "runtime/cu130-packages")


def torch_marker(deployment):
    runtime = deployment / "runtime"
    if not enabled():
        return runtime / "cu130-packages/torch/__init__.py"
    # Portable Python places Lib under Scripts. The build machine uses a venv.
    portable = runtime / "venv/Scripts/Lib/site-packages/torch/__init__.py"
    return portable if portable.is_file() else runtime / "venv/Lib/site-packages/torch/__init__.py"


def clip_device():
    return "cpu" if enabled() else "default"


def attention():
    return "pytorch attention" if enabled() else "comfy kitchen attention"



def requested_trial(snapshot):
    """Only a new, explicitly requested H3 trial uses the short self-check format."""
    if (not enabled() or snapshot.get("mode") != "preview" or snapshot.get("video_model") != "h3"
            or len(snapshot.get("shots", [])) != 1):
        return None
    if not any(re.search(r"(?:^|[。！？!?,，\s])6\s*GB\s*试拍(?:[。！？!?,，\s]|$)", text, re.I)
               for text in snapshot.get("creator_notes", [])):
        return None
    directory = os.environ.get("VIDEOENGINE_SELFCHECK_DIR")
    if not directory:
        raise ValueError("6 GB 试拍需要安装自检记录。")
    proof = json.loads((Path(directory) / "verified.json").read_bytes())
    spec = (proof.get("width"), proof.get("height"), proof.get("frames"))
    if proof.get("state") != "passed" or proof.get("profile") != COMPAT or spec not in COMPAT_SPECS:
        raise ValueError("6 GB 试拍未找到通过的兼容版自检规格。")
    return list(spec)


def trial_spec(shot):
    if "compat_trial" not in shot:
        return None
    spec = tuple(shot["compat_trial"])
    if (not enabled() or spec not in COMPAT_SPECS or shot.get("video_model") != "h3"
            or shot.get("sequence_length", 1) != 1):
        raise ValueError("6 GB 试拍仅适用于兼容配置下的 H3 单镜预览。")
    return spec
