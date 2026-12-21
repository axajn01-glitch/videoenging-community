"""Creative settings for new projects and takes. Optional NVML readings, no model loads or downloads.

The caller owns authorization, a fresh project snapshot, optimistic concurrency and
the encompassing SQLite transaction. Production continues to use its original
routing, integrity checks and profile-specific self-checks.
"""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
import re
import threading
import time
import subprocess
import hashlib
import json
import os
from pathlib import Path

from . import memory


# The same locked list as tools/verify_delivery.py. Never enumerate cache contents.
_LOCK = Path(__file__).resolve().parents[1] / "installer/models.json"
_LOCK_SHA = "5beeeff365c9555d477d4b7ee6c03871c8bca0cffdb95dd1da2afcf9bf3e6cf2"
_COMMAND = {"auto": "本片用自动", "h3": "本片用H3", "wan": "本片用Wan"}
_PROFILES = {"standard-cu130": "标准配置", "compat6-cu128": "6 GB 兼容配置"}
_TOPICS = {"aspect_ratio", "sound"}


class ModelUnavailable(ValueError):
    """The creator's explicit panel selection can no longer be honored."""


def selected_model(db, project, requested_film_model, notes, *, confirm=False):
    """Insert the panel instruction at its original position without editing chat.

    Only new film jobs call this function. A later explicit message, including a
    return to automatic selection, wins under the existing text parser.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ve_film_model'").fetchone():
        return requested_film_model(notes)
    row = db.execute("""SELECT choice, at_turn FROM ve_film_model v JOIN projects p
                        ON p.id=v.project AND p.owner=v.owner WHERE v.project=?""", (project,)).fetchone()
    if not row or row[0] not in _COMMAND or type(row[1]) is not int or not 0 <= row[1] <= len(notes):
        return requested_film_model(notes)
    at = row[1]
    model = requested_film_model([*notes[:at], _COMMAND[row[0]], *notes[at:]])
    if confirm and model == row[0] and model != "auto" and model not in available_models():
        raise ModelUnavailable("本片指定的视频模型已不可用。请在创作参数中重新选择，尚未开始制作。")
    return model


def _device():
    gpu = os.environ.get("VIDEOENGINE_GPU_UUID", "")
    profile = os.environ.get("VIDEOENGINE_PROFILE")
    if profile not in _PROFILES or not gpu.startswith("GPU-") or len(gpu) < 12:
        return None
    return profile, gpu


def _device_key(workspace_id):
    # Use launcher-provided identity only. Never persist or expose the hardware ID.
    device = _device()
    if not workspace_id or not device:
        return None
    return hashlib.sha256(json.dumps([workspace_id, *device]).encode()).hexdigest()


def tag_job(snapshot):
    """Only original productions can serve as local timing references."""
    if snapshot.get("mode") not in ("rough_cut", "preview") or snapshot.get("source_job"):
        return
    group = _device_key(snapshot.get("submitted_with", {}).get("workspace_id"))
    if group:
        snapshot["ve_device_group"] = group


def _inventory():
    """Match the pinned cache and per-task runtime markers without opening weights."""
    if os.environ.get("VIDEOENGINE_PROFILE") and not _device():
        return set()
    root = Path(os.environ.get("VIDEOENGINE_CACHE_ROOT", Path.home() / ".cache/VIDEOENGINE")).resolve()
    with _LOCK.open("rb") as source:
        raw = source.read(65537)
    if hashlib.sha256(raw).hexdigest() != _LOCK_SHA:
        return set()
    rows = json.loads(raw)["files"]
    if len(rows) != 13:
        return set()

    def present(name, size=None):
        try:
            path = root / name
            return (path.is_file() and path.resolve() == path
                    and (size is None or path.stat().st_size == size))
        except (OSError, RuntimeError):
            return False

    # File numbers match the immutable manifest above. W006/W008 are shared
    # by H3 video and image. This is a presence check, not full hash verification.
    have = {i for i, r in enumerate(rows, 1) if present(r["path"], r["bytes"])}
    found = set()
    if 1 in have and present("step3/text/runtime/llama-server.exe"):
        found.add("qwen")
    if {11, 12, 13} <= have and present("step2/runtime/ComfyUI/main.py"):
        py = os.environ.get("VIDEOENGINE_PYTHON")
        if (py and Path(py).is_file()) or (not py and present("step2/runtime/venv/Scripts/python.exe")):
            found.add("wan")
    # Use the runtime's existing lightweight checks for nodes, kitchen, torch
    # markers and per-model prerequisites. They do not launch model services.
    for name, module, required in (
        ("h3", "h3", {5, 6, 7, 8}),
        ("h3-image", "first_frame_editor", {6, 8, 9, 10}),
        ("ming", "first_frame_ming", {2, 3, 4}),
    ):
        if required <= have:
            try:
                from importlib import import_module
                if import_module("." + module, __package__).installed():
                    found.add(name)
            except (AttributeError, ImportError, KeyError, OSError, TypeError, ValueError):
                continue
    return found


def available_models():
    try:
        return _inventory()
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return set()


def _duration(notes, project):
    # Follow the planner's explicit total and per-shot constraints, without
    # invoking plan(), an LLM, or any service.
    try:
        from .planner import _production_sources, _shot_durations
        sources, _ = _production_sources(notes)
        return round(sum(_shot_durations(sources, project["outline"], len(project["shots"]))), 3)
    except (ImportError, KeyError, OSError, TypeError, ValueError, OverflowError):
        return None


# Match editing._SPEAK without creating an audio file, pronouncing text, or falling
# back to an unrelated desktop voice. Registry presence alone cannot prove this.
_SELECT_VOICE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,
        [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [Globalization.CultureInfo]::GetCultureInfo('zh-CN'))
    if ($voice.Voice.Culture.TwoLetterISOLanguageName -eq 'zh') { [Console]::Write('available') }
    elseif ($voice.Voice) { [Console]::Write('missing') }
} finally { $voice.Dispose() }
"""


def _probe_voice():
    if os.name != "nt":
        return "unknown"
    try:
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        p = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", _SELECT_VOICE],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=7,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode == 0 and p.stdout in (b"available", b"missing"):
            return p.stdout.decode("ascii")
    except (KeyError, OSError, subprocess.SubprocessError, ValueError):
        pass
    return "unknown"


_voice_result = ("unknown", 0.0)
_voice_lock = threading.Lock()


def _voice_status():
    """Coalesce the first on-demand probe. Never start a subprocess in a render loop."""
    global _voice_result
    status, until = _voice_result
    if os.name != "nt" or time.monotonic() < until or not _VOICE_ALLOWED.get():
        return status
    if not _voice_lock.acquire(blocking=False):
        return "unknown"

    def refresh():
        global _voice_result
        try:
            value = _probe_voice()
            _voice_result = (value, time.monotonic() + (60 if value == "unknown" else 600))
        finally:
            _voice_lock.release()

    try:
        threading.Thread(target=refresh, daemon=True).start()
    except (OSError, RuntimeError):
        _voice_lock.release()
    return "unknown"


def _narration(db, project):
    """A draft may have no plan yet. Never count text from a different film."""
    voice = _voice_status()
    info = {
        "available": "Windows 已选到中文语音。实际发声以制作结果为准。",
        "missing": "未找到完整的 Windows 中文语音组件，请先检查系统语音设置。",
        "unknown": "暂未核实本机中文语音，请稍后重开面板或检查系统语音设置。",
    }[voice]
    shots = project.get("shots") or []
    lines = None
    job = project.get("active_version_job")
    if job and project.get("status") == "completed" and any(
            row[1] == "plan" for row in db.execute("PRAGMA table_info(jobs)")):
        row = db.execute("""SELECT j.plan FROM jobs j JOIN projects p ON p.id=j.project
                          WHERE j.id=? AND j.project=? AND j.state='complete' AND p.owner=?""",
                         (job, project["id"], project["owner"])).fetchone()
        try:
            plan = json.loads(row[0]) if row and row[0] else {}
            script = plan.get("shots") if isinstance(plan, dict) else None
            if isinstance(script, list) and script and all(
                    isinstance(s, dict) and isinstance(s.get("narration", ""), str) for s in script):
                shots = script
                lines = sum(bool(s.get("narration", "").strip()) for s in shots)
        except (ValueError, TypeError, RecursionError):
            pass
    if lines is None:
        info += "下一次新拍时按剧本生成旁白词，可在对话里补充原句。"
    elif lines:
        info += f"采用版 {len(shots)} 镜中有 {lines} 镜写了旁白词。"
    else:
        info += "采用版剧本没有旁白词。请在对话中写明下一次新拍要说的内容。"
    return dict(voice=voice, lines=lines, shots=len(shots), message="旁白保留环境声。" + info)


def _nvml_memory(gpu):
    """Sample the selected adapter only. NVML does not create a CUDA context."""
    import ctypes as c

    class Memory(c.Structure):
        _fields_ = [(key, c.c_uint64) for key in ("total", "free", "used")]

    # LOAD_LIBRARY_SEARCH_SYSTEM32. Never load a DLL from the project or PATH.
    lib = c.WinDLL("nvml.dll", winmode=0x800)
    if lib.nvmlInit_v2():
        return None
    try:
        handle, info = c.c_void_p(), Memory()
        if lib.nvmlDeviceGetHandleByUUID(gpu.encode("ascii"), c.byref(handle)):
            return None
        if not handle.value or lib.nvmlDeviceGetMemoryInfo(handle, c.byref(info)):
            return None
        if not 0 <= info.free <= info.total or not 0 < info.total < 1 << 50:
            return None
        if info.used > info.total:
            return None
        return info.free >> 20, info.total >> 20, info.used >> 20
    finally:
        lib.nvmlShutdown()


def _sample_device():
    device = _device()
    if not device or os.name != "nt" or not re.fullmatch(
            r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", device[1]):
        return None
    return device[1]


def _sample(gpu):
    try:
        return _nvml_memory(gpu)
    except (OSError, AttributeError, ValueError):
        return None


_VOICE_ALLOWED = ContextVar("videoengine_voice_probe", default=False)
_SPACE = ContextVar("videoengine_gpu_space", default=None)


@asynccontextmanager
async def resource_hint():
    """Perform at most one optional driver query outside SQLite and off the UI thread."""
    gpu = _sample_device()
    sample = None
    if gpu:
        try:
            sample = await asyncio.wait_for(asyncio.to_thread(_sample, gpu), 0.12)
        except (TimeoutError, RuntimeError, OSError):
            pass
    probe = _VOICE_ALLOWED.set(bool(gpu))
    token = _SPACE.set(sample)
    try:
        yield
    finally:
        _SPACE.reset(token)
        _VOICE_ALLOWED.reset(probe)


class _Meter:
    def __init__(self):
        self.first = self.peak = self.total = None
        self.count = 0
        self.stop = threading.Event()

    def observe(self, gpu):
        while not self.stop.is_set():
            sample = _sample(gpu)
            if not sample or self.stop.is_set():
                break
            _, total, used = sample
            if self.total is None:
                self.first, self.total, self.peak = used, total, used
            if total != self.total:
                self.count = 0
                break
            self.peak = max(self.peak, used)
            self.count += 1
            self.stop.wait(5)

    def finish(self, payload, resumed):
        self.stop.set()
        if resumed:
            # A pause may include hours of waiting, so exclude it from time estimates.
            payload["ve_resumed"] = True
        elif self.count >= 2:
            payload["ve_gpu"] = dict(scope="device", total_mib=self.total, samples=self.count,
                                     peak_mib=self.peak, first_mib=self.first)


@asynccontextmanager
async def measure(snapshot, workspace):
    """Telemetry is optional. Never wait for the driver to start or finish a production."""
    meter = _Meter()
    gpu = _sample_device()
    if (gpu and snapshot.get("mode") == "rough_cut" and not snapshot.get("source_job")
            and snapshot.get("ve_device_group") == _device_key(workspace)):
        try:
            threading.Thread(target=meter.observe, args=(gpu,), daemon=True).start()
        except (OSError, RuntimeError):
            pass
    try:
        yield meter
    finally:
        meter.stop.set()


def _peaks(raw):
    try:
        data = json.loads(raw)
        total, peak, first, count = (data[k] for k in ("total_mib", "peak_mib", "first_mib", "samples"))
        if (data["scope"] == "device" and all(type(x) is int for x in (total, peak, first, count))
                and count >= 2 and 0 <= first <= peak <= total and peak > 0):
            return peak, peak - first
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    return None, None


def _history(db, p, group, device, *, sound=None):
    """No old device guesses, auto-routing mixtures, pickups, resumes, or re-edits."""
    rows = db.execute("""
        SELECT j.created, m.created, json_extract(j.snapshot,'$.video_model'),
               json_extract(m.payload,'$.cuts'), json_extract(m.payload,'$.ve_gpu'),
               json_extract(j.snapshot,'$.selected_frames')
        FROM jobs j JOIN projects p ON p.id=j.project
        JOIN messages m ON m.project=j.project AND m.kind='video' AND json_extract(m.payload,'$.job')=j.id
        WHERE j.state='complete' AND p.owner=? AND j.error IS NULL
          AND json_extract(j.snapshot,'$.mode')='rough_cut'
          AND json_extract(j.snapshot,'$.source_job') IS NULL
          AND NOT coalesce(json_extract(m.payload,'$.ve_resumed'),0)
          AND NOT coalesce(json_extract(j.snapshot,'$.targeted_retake'),0)
          AND json_extract(j.snapshot,'$.ve_device_group')=?
          AND (? IS NULL OR coalesce(json_extract(j.snapshot,'$.preferences.sound'),'环境声')=?)
          AND (json_extract(j.snapshot,'$.reference_id') IS NOT NULL)=?
          AND json_array_length(j.snapshot,'$.shots')=?
        ORDER BY m.id DESC LIMIT 32""", (p["owner"], group, sound, sound, bool(p.get("reference_id")), len(p["shots"])))
    samples = []
    frames = {str(f["shot"]) for f in p.get("first_frames", []) if f.get("selected") and f.get("shot")}
    for start, end, model, raw, gpu, selected in rows:
        try:
            elapsed = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
            cuts = json.loads(raw)
            selections = json.loads(selected) if selected else {}
            if not isinstance(selections, dict) or set(selections) != frames:
                continue
            peak, rise = _peaks(gpu)
            if (model not in ("wan", "h3") or elapsed <= 0 or not isinstance(cuts, list) or not cuts
                    or len(cuts) != len(p["shots"]) or not all(isinstance(c, dict) for c in cuts)
                    or cuts[0]["timeline_start"] != 0
                    or any(c.get("shot", i+1) != i+1 for i, c in enumerate(cuts))
                    or any(c["size"] != cuts[0]["size"] or c["timeline_end"] <= c["timeline_start"] or
                           (i and cuts[i-1]["timeline_end"] != c["timeline_start"]) for i, c in enumerate(cuts))):
                continue
            width, height = cuts[0]["size"]
            seconds = round(cuts[-1]["timeline_end"], 3)
            if not 0 < seconds <= 8 * len(cuts) or (width, height) not in ((480, 640), (640, 480)):
                continue
        except (IndexError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            continue
        samples.append(dict(task="粗剪", model=model, width=width, height=height, device=device,
                            seconds=seconds, elapsed=elapsed, peak_mb=peak, rise_mb=rise))
    return samples


def capabilities(workspace, db, project, requested_film_model):
    """Return safe, display-only summaries. Incomplete evidence never enables a new model."""
    shots = project.get("shots") or []
    task = "单镜预览" if len(shots) == 1 else "粗剪"
    result = dict(task=task, models=[], history=[], device="", seconds=None,
                  notice="未核实本机模型与运行组件，保留现有制作设置。")
    if not workspace.terms.accepted(project["owner"]):
        return result
    result.update(narration=_narration(db, project), available_mb=None, total_mb=None)
    if (sample := _SPACE.get()) is not None:
        result.update(available_mb=sample[0], total_mb=sample[1])
    notes = [r[0] for r in db.execute("""SELECT text FROM messages WHERE project=?
             AND role='user' AND kind='text' ORDER BY id""", (project["id"],))]
    selected = selected_model(db, project["id"], requested_film_model, notes)
    group = _device_key(getattr(workspace, "wid", None))
    if group:
        result["device"] = _PROFILES[os.environ["VIDEOENGINE_PROFILE"]]
    if len(shots) > 1 and project.get("outline"):
        result["seconds"] = _duration(notes, project)
        if group and result["seconds"]:
            prefs = project.get("preferences", {}).get("effective", {})
            result["history"] = _history(db, project, group, result["device"], sound=prefs.get("sound", "环境声"))
    found = available_models()
    if not found:
        return result

    notices = ["本机清单与文件存在性检查。制作时仍按原流程校验权重。"]
    if group and os.environ["VIDEOENGINE_PROFILE"] == "compat6-cu128":
        notices.append("6 GB 短试拍沿用自检规格，常规多镜制作未在该配置验收。")
    if selected != "auto" and selected not in found:
        notices.append("原指定的视频模型在当前设备未核实，未代为更换。")
    routes = found & {"h3", "wan"}
    if not routes:
        notices.append("尚无已核实的视频模型。")
    for model, label in (("auto", "自动选型"), ("h3", "MiniMax H3"), ("wan", "Wan 2.2 TI2V 5B")):
        if routes and (model == "auto" or model in routes):
            result["models"].append(dict(id=model, label=label, task=task, available=True,
                                         selectable=True, selected=selected == model, reason="仅用于本片新拍摄"))
    for model, label, role in (("qwen","Qwen3-4B","编剧"), ("ming","Ming Image 0.2","首帧生成"),
                               ("h3-image","MiniMax H3-Image","首帧编辑")):
        if model in found:
            result["models"].append(dict(id=model, label=label, task=role, available=True,
                                         selectable=False, selected=True, reason="当前任务固定使用"))
    result["notice"] = "".join(notices)
    return result


def _topics(values):
    if (not isinstance(values, list) or any(not isinstance(k, str) or k not in _TOPICS for k in values)
            or len(set(values)) != len(values)):
        raise ValueError("选项无效，请重新打开创作参数。")
    return set(values)


def require_model(caps, task, model):
    if (not isinstance(model, str) or model not in _COMMAND or task != caps["task"]
            or task not in {"粗剪", "单镜预览"}
            or not any(m["id"] == model and m["task"] == task and m["available"] is True
                       and m["selectable"] is True for m in caps["models"])):
        raise ValueError("本机模型或适用任务已变化，请重新核对。")


def update_preset(workspace, db, project, payload, caps):
    """Save one opt-in personal shortcut. Never change the project's actual settings here."""
    user = project["owner"]
    if not db.in_transaction or not workspace.terms.accepted(user):
        raise ValueError("请重新确认当前用户的使用协议。")
    if payload is not None:
        if (not isinstance(payload, dict) or set(payload) != _TOPICS | {"model"}
                or any(not isinstance(payload[k], str) or payload[k] not in memory.VALUES[k] for k in _TOPICS)):
            raise ValueError("请选择完整的画幅、声音和本机视频模型。")
        require_model(caps, caps["task"], payload["model"])
    db.execute("""CREATE TABLE IF NOT EXISTS ve_preset(
                  owner TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                  rev INTEGER NOT NULL, body TEXT)""")
    db.execute("""INSERT INTO ve_preset(owner, rev, body) VALUES(?, 1, ?)
                  ON CONFLICT(owner) DO UPDATE SET rev=rev+1, body=excluded.body""",
               (user, json.dumps(payload, ensure_ascii=False) if payload is not None else None))


def apply_params(workspace, db, project, payload, caps):
    """Apply one fully validated change set under the caller's transaction.

    caps MUST be recomputed by the server at write time. No client model catalog
    or file path is accepted. Fixed tasks and creative specs cannot be altered.
    """
    user, pid = project["owner"], project["id"]
    if not db.in_transaction:
        raise ValueError("请在同一次事务内保存创作参数。")
    if not workspace.terms.accepted(user):
        raise ValueError("请重新确认当前用户的使用协议。")
    if not isinstance(payload, dict) or set(payload) != {"project","defaults","muted","forget","models"}:
        raise ValueError("设置内容不完整。")
    for scope in ("project", "defaults"):
        changes = payload[scope]
        if not isinstance(changes, dict) or any(
                k not in _TOPICS or not isinstance(v, str) or (v != "" and v not in memory.VALUES[k])
                for k, v in changes.items()):
            raise ValueError("只可使用当前支持的画幅与声音。")
    mute = _topics(payload["muted"])
    forget = _topics(payload["forget"])
    if forget.intersection(payload["defaults"]):
        raise ValueError("忘掉与修改同一项默认值不能同时执行。")
    models = payload["models"]
    if not isinstance(models, dict) or len(models) > 1:
        raise ValueError("请选择本片的视频模型。")
    if models:
        task, model = next(iter(models.items()))
        require_model(caps, task, model)

    prefs = memory.preferences(db, user, pid)
    stage = "storyboard" if project.get("outline") else "concept"

    def command(text):
        if not memory.handle(db, user, pid, stage, text)["handled"]:
            raise ValueError("原有偏好指令不支持此操作，本次设置未保存。")

    for scope, prefix in (("project", "这次用"), ("defaults", "以后默认用")):
        for key, value in payload[scope].items():
            if prefs[scope].get(key, "") == value:
                continue
            if value:
                command(prefix + value)
            elif scope == "project":
                db.execute("DELETE FROM memory_choices WHERE user_id=? AND project_id=? AND topic=?",
                           (user, pid, key))
            else:
                # Clearing the default retains recommendation evidence; forgetting is separate.
                db.execute("UPDATE memory_settings SET default_value=NULL WHERE user_id=? AND topic=?",
                           (user, key))
    # The panel has its own explicit confirmation and applies all settings atomically.
    memory.forget(db, user, sorted(forget))
    for key in sorted(mute.symmetric_difference(prefs["muted"]) & _TOPICS):
        command(("关闭" if key in mute else "恢复") + memory.LABELS[key] + "提醒")
    if models:
        db.execute("""CREATE TABLE IF NOT EXISTS ve_film_model(
                   project TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                   owner TEXT NOT NULL, choice TEXT NOT NULL, at_turn INTEGER NOT NULL)""")
        db.execute("""INSERT INTO ve_film_model(project,owner,choice,at_turn)
                   VALUES(?,?,?,(SELECT COUNT(*) FROM messages WHERE project=? AND role='user' AND kind='text'))
                   ON CONFLICT(project) DO UPDATE SET choice=excluded.choice,
                   at_turn=excluded.at_turn, owner=excluded.owner""", (pid, user, model, pid))
    return memory.preferences(db, user, pid)
