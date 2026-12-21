"""Read-only preflight, then an explicitly authorized isolated Windows text trial.

From the source checkout, use Python -IBX utf8 tools/writer_eval.py --cache DIR.
DIR is the isolated step3/text directory containing runtime/ and the chosen GGUF.
Preflight never starts a model or opens a socket. After authorization and host
disconnection, append --run 1 4 director parameters --transport http
--max-calls 4 --output NEW_DIR. Use --run edits for the entire edit set.
Run each model/transport in a fresh process. No installer, registry or film writes.
"""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
from statistics import median
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from videoengine import planner, ve_params, writer_model
from tools.step6_offline import active_interfaces


def cases():
    # Use the same expectations as the deterministic rule tests. No project I/O.
    sys.path.insert(0, str(ROOT / "tests"))
    try:
        from test_shot_intent import samples
        return {str(i): row for i, row in enumerate(samples(), 1)}
    finally:
        sys.path.pop(0)


def check_edit(row, result):
    """Check the committed textual scope. Generated meaning still needs review."""
    intent = result.get("intent", {})
    shots = result.get("shots", [])
    keys = ("edited", "source", "orientation", "confirm", "clarify")
    match = all(intent.get(key) == row[key] for key in keys)
    if row["clarify"]:
        ok = result.get("ready") is False and not shots and bool(result.get("reply"))
        return dict(scope_ok=match and ok, unintended=len(shots))
    # A supported no-op emits a message, not an empty replacement draft.
    # Keep the literal edit score strict and report the no-op separately.
    if (match and result.get("already_satisfied") is True and result.get("ready") is False
            and shots == [] and not result.get("outline") and result.get("reply")):
        from videoengine import shot_intent
        edit = shot_intent.parse(row["text"], len(row["shots"]))
        if (edit and edit.metadata() == {k: row[k] for k in keys}
                and shot_intent.satisfied_subject(row["text"], edit, row["shots"])):
            return dict(scope_ok=False, unintended=0, already_satisfied=True)
    wrong = 0
    written = True
    for i, origin in enumerate(row["source"], 1):
        current = shots[i-1] if i <= len(shots) else ""
        prior = row["shots"][origin-1] if origin else ""
        if i in row["edited"]:
            written &= bool(current.strip()) and current != prior
        elif current != prior:
            wrong += 1
    wrong += max(0, len(shots) - row["count"])
    ok = result.get("ready") is True and len(shots) == row["count"] and not wrong
    return dict(scope_ok=match and ok and written, unintended=wrong)


def execute(key, rows):
    if key == "chat":
        return planner.discuss([planner._user("拍海边女孩看日落，最后起身离开。")], {})
    if key == "director":
        return planner.suggest_shot_action("女孩伸手拿起杯子，再轻轻放回。", "拿杯子前犹豫一下。", 1, 2)
    if key == "parameters":
        from videoengine import ve_assist
        payload = dict(text="拍横屏海边远景，只要环境声。", aspect_ratio="竖屏", sound="无声", model="auto")
        return ve_assist.parameter_suggestion(payload, {"models": []}, lambda _: "auto")
    row = rows[key]
    history = [dict(role="assistant", content="待确认", proposal_shots=row["shots"][:],
                    proposal_outline="海边小憩", proposal_shot_count=len(row["shots"])),
               planner._user(row["text"])]
    return planner.discuss(history, {})


def stats(records, n):
    edits = [r for r in records if "expected" in r]
    model = [r for r in edits if r["calls"]]
    rules = [r for r in edits if not r["calls"] and not r.get("error")]
    times = [r["seconds"] for r in records if r["calls"] and not r.get("error")]
    def group(subset):
        passed = sum(bool(r.get("scope_ok")) for r in subset)
        return dict(n=len(subset), scope_correct=passed,
                    scope_rate=passed/len(subset) if subset else None)
    return dict(edits=group(edits), rule_only=group(rules), model=group(model),
                untested=n-len(edits), failed=sum("error" in r for r in records),
                unintended=sum(r.get("unintended", 0) for r in edits),
                already_satisfied=sum(bool(r.get("already_satisfied")) for r in edits),
                malformed_json=sum(c.get("malformed_json", False) for r in records for c in r["calls"]),
                first_model_seconds=next((r["seconds"] for r in records if r["calls"]), None),
                median_seconds=median(times) if times else None,
                p95_seconds=sorted(times)[math.ceil(.95*len(times))-1] if times else None,
                semantic_accuracy=None, requires_output_review=True)


def require_offline():
    # Passive adapter inspection only. Never use the public probe in step6_offline.sample.
    if os.name != "nt" or active_interfaces():
        raise RuntimeError("无法确认 Windows 已断开非回环连接，暂停文字验证。")


def monitor(done, unsafe, usage):
    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("other", ctypes.c_uint64*5)]
    memory = Memory()
    memory.length = ctypes.sizeof(memory)
    gpu = ve_params._sample_device()
    while not done.is_set():
        try:
            require_offline()
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                mib = (memory.total - memory.free) >> 20
                usage["system_peak_mib"] = max(usage["system_peak_mib"] or 0, mib)
            sample = ve_params._sample(gpu) if gpu else None
            if sample:
                usage["device_peak_mib"] = max(usage["device_peak_mib"] or 0, sample[2])
            usage["samples"] += 1
        except Exception:
            unsafe.set()
            break
        done.wait(.5)


class Trace:
    """Bound actual requests, including planner retries. Only synthetic prompts are used."""
    def __init__(self, limit, unsafe):
        self.remaining = limit
        self.unsafe = unsafe
        self.calls = []
        self.http = planner._request
        self.stdio = planner._stdio_completion

    def request(self, path, payload=None, timeout=4):
        if payload is None:
            return self.http(path, timeout=timeout)
        return self.record(payload, lambda: self.http(path, payload, timeout))

    def completion(self, payload, timeout):
        return self.record(payload, lambda: self.stdio(payload, timeout))

    def record(self, payload, call):
        require_offline()
        if self.unsafe.is_set() or not self.remaining:
            raise RuntimeError("本轮验证已暂停。")
        self.remaining -= 1
        record = {"input": dict(payload)}
        self.calls.append(record)
        reply = call()
        record["output"] = reply
        try:
            item = reply["choices"][0] if "choices" in reply else reply
            json.loads(item["message"]["content"])
        except (KeyError, ValueError, TypeError, IndexError):
            record["malformed_json"] = True
        return reply


def run(args, rows, info):
    require_offline()
    path = args.output.resolve()
    path.mkdir(parents=True, exist_ok=False)
    info["runtime"] = planner.configure_writer_trial(
        args.profile, args.cache, path, args.port, args.transport)
    info.update(transport=args.transport, ctx=8192, threads=6, reasoning=False,
                gpu_layers=0, requested=args.run, max_calls=args.max_calls)
    usage = dict(samples=0, system_peak_mib=None, device_peak_mib=None)
    done, unsafe = threading.Event(), threading.Event()
    trace = Trace(args.max_calls, unsafe)
    watcher = threading.Thread(target=monitor, args=(done, unsafe, usage), daemon=True)
    records = []
    watcher.start()
    planner._request, planner._stdio_completion = trace.request, trace.completion
    try:
        for key in args.run:
            require_offline()
            if unsafe.is_set() or not trace.remaining:
                break
            trace.calls = []
            row = dict(case=key, calls=trace.calls)
            if key in rows:
                row["expected"] = rows[key]
            begin = time.perf_counter()
            try:
                row["result"] = execute(key, rows)
                if key in rows:
                    row.update(check_edit(rows[key], row["result"]))
            except planner.DraftEditRejected as exc:
                # A rejected proposal has no side effects. Preserve it as a
                # failure and still test the remaining independent fixtures.
                row.update(error=str(exc)[:400], rejected=True, scope_ok=False)
            except Exception as exc:
                row["error"] = type(exc).__name__ + " " + str(exc)[:400]
            row["seconds"] = round(time.perf_counter()-begin, 4)
            records.append(row)
            (path / (key + ".json")).write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf8")
            if row.get("unintended") or (row.get("error") and not row.get("rejected")):
                break
        require_offline()
    finally:
        done.set()
        watcher.join(timeout=3)
        planner._request, planner._stdio_completion = trace.http, trace.stdio
        info["released_owned_server"] = planner.release_text_service()
        info.update(stats(records, len(rows)), usage=usage, isolation_lost=unsafe.is_set(),
                    unrun=args.run[len(records):])
        (path / "summary.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf8")
    return 1 if (unsafe.is_set() or info["failed"] or info["unrun"]
                 or any(not r.get("scope_ok", True) for r in records)) else 0


def main():
    profiles = {p.name: p for p in (writer_model.DEFAULT, writer_model.TARGET)}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cache", type=Path, required=True, help="隔离 step3/text 目录")
    parser.add_argument("--profile", choices=profiles, default=writer_model.TARGET.name)
    parser.add_argument("--run", nargs="+", help="仅在本次已获授权且严格离线时指定测试编号")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--transport", choices=("http", "stdio"))
    parser.add_argument("--port", type=int, default=28194)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    rows = cases()
    args.profile = profiles[args.profile]
    writer = args.profile
    info = dict(writer=vars(writer), dataset_size=len(rows),
                dataset_sha256=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                runtime_version="b12669", license="Apache-2.0", installed_by_trial=False,
                file_page=f"https://huggingface.co/{writer.source}/blob/{writer.revision}/{writer.filename}")
    if args.cache.is_dir():
        info["free_bytes"] = shutil.disk_usage(args.cache).free
    if not args.run:
        info["missing"] = [s for s in (writer.filename, "runtime/llama-server.exe",
                                       "runtime/llama-completion.exe") if not (args.cache / s).is_file()]
        try:
            info["runtime"] = writer_model.verify_trial(args.cache, writer)
        except (OSError, ValueError) as exc:
            info["error"] = str(exc)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return int("error" in info)
    if "edits" in args.run:
        args.run = [k for k in args.run if k != "edits"] + list(rows)
    if (not args.transport or not args.output or not args.max_calls or args.max_calls < 1
            or not set(args.run) <= set(rows) | {"chat", "director", "parameters"}
            or len(args.run) != len(set(args.run))):
        parser.error("指定唯一有效样本、--transport、--max-calls 和新的 --output 目录。")
    return run(args, rows, info)


if __name__ == "__main__":
    raise SystemExit(main())
