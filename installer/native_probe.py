"""Check the actual private CPU extensions before any model transfers or GPU work."""

import argparse
import importlib
import json
import os
from pathlib import Path
import sys
import traceback


# These pinned extension modules exercise native DLL search and the long paths
# in the portable runtime. Importing top-level scipy alone would miss some DLLs.
EXTENSIONS = (
    "numpy._core._multiarray_umath",
    "scipy.linalg._fblas",
    "scipy.sparse.linalg._eigen.arpack._arpacklib",
    "scipy.spatial.transform._rigid_transform_cy",
    "sentencepiece._sentencepiece",
)


def check_imports(report):
    cache = Path(os.environ["VIDEOENGINE_CACHE_ROOT"]).resolve(strict=True)
    scripts = cache / "h3-first-frame/runtime/venv/Scripts"
    if (not sys.flags.isolated or not sys.dont_write_bytecode
            or not Path(sys.executable).samefile(scripts / "python.exe")):
        raise RuntimeError("请使用该安装槽的独立 Python（-I -B）。")
    site = scripts / "Lib/site-packages"
    for name in EXTENSIONS:
        report["checking"] = name
        module = importlib.import_module(name)
        path = Path(module.__file__).resolve(strict=True)
        if path.suffix.lower() != ".pyd" or not path.is_relative_to(site):
            raise RuntimeError(f"{name} 不是该安装槽的原生组件。")
        report["loaded"].append(name)
    del report["checking"]


def run(output):
    report = {"passed": False, "loaded": [], "scope": "CPU extension imports"}
    try:
        check_imports(report)
        report["passed"] = True
    except Exception as exc:
        report.update(error=str(exc), traceback=traceback.format_exc())
    # A retry gets a fresh path from setup; never erase the failed attempt.
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    if report["passed"]:
        return 0
    print(report["traceback"], file=sys.stderr)
    example = Path(output.resolve().anchor) / "VE"
    print(f"本地运行组件 {report.get('checking', 'Python')} 未能载入，已在下载模型前停止。"
          f"如提示文件名过长，请选择较短的可写空目录（如 {example}）。"
          f"保留原安装、项目与断点。诊断记录见 {output}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    sys.exit(run(parser.parse_args().output))
