"""Paths shared by portable installations and developer workspaces."""

import os
from pathlib import Path


CACHE_ROOT = Path(os.environ.get("VIDEOENGINE_CACHE_ROOT", Path.home() / ".cache/VIDEOENGINE")).resolve()


def h3_python(deployment):
    return Path(os.environ.get("VIDEOENGINE_PYTHON", deployment / "runtime/venv/Scripts/python.exe"))
