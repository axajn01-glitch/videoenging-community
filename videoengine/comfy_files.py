"""File transport for the pinned Comfy runtimes on machines without loopback access."""

import io
import errno
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid
from urllib.parse import parse_qs, urlsplit

from .recovery import write_json


def claim_worker_file(path):
    """Return a held, process-scoped lock, or None while another worker owns it."""
    stream = path.open("a+b")
    try:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        stream.close()
        if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            return None
        raise
    return stream


class FileComfy:
    def __init__(self, directory, command, env):
        self.directory = directory
        self.base = directory.as_uri()
        self.command = command
        self.env = env
        self.children = {}
        self.observed_running = set()
        self.metadata = None

    def _start(self, task, mode):
        worker = Path(__file__).with_name("comfy_worker.py")
        args = [self.command[0], "-B", "-u", str(worker), str(task), mode, *self.command[2:]]
        with (task / "worker.log").open("ab") as output:
            return subprocess.Popen(args, cwd=Path(self.command[2]).parent, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def inspect(self):
        if self.metadata is None:
            with tempfile.TemporaryDirectory(prefix="inspect-", dir=self.directory) as tmp:
                task = Path(tmp)
                proc = self._start(task, "inspect")
                try:
                    code = proc.wait(240)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
                if code or not (task / "metadata.json").is_file():
                    detail = (task / "worker.log").read_bytes()[-2400:].decode("utf-8", "replace")
                    raise RuntimeError("无法启动本地 Comfy 文件工作进程：" + detail)
                self.metadata = json.loads((task / "metadata.json").read_bytes())
        return self.metadata

    def read(self, route, data=None, content_type="application/json"):
        if route in {"/system_stats", "/object_info"}:
            return self.inspect()[route]
        if route == "/prompt":
            payload = json.loads(data)
            key = str(uuid.UUID(payload["prompt_id"]))
            task = self.directory / "jobs" / key
            task.parent.mkdir(exist_ok=True)
            try:
                task.mkdir()
            except FileExistsError:
                if json.loads((task / "request.json").read_bytes()) != payload:
                    raise ValueError("这个推理编号已绑定其他工作流。")
            else:
                write_json(task / "request.json", payload)
                child = self._start(task, "execute")
                self.children[key] = child
                # The child also registers at entry. Persist identity before acknowledging
                # submission so a restarted workbench can recognize a live computation.
                import psutil
                try:
                    created = psutil.Process(child.pid).create_time()
                    write_json(task / "worker.json", {"pid": child.pid, "created": created,
                                                       "awaiting_lease": True})
                except psutil.NoSuchProcess:
                    pass
            return {"prompt_id": key}
        if route.startswith("/history/"):
            key = str(uuid.UUID(route.removeprefix("/history/")))
            task = self.directory / "jobs" / key
            history = task / "history.json"
            if history.is_file():
                return {key: json.loads(history.read_bytes())}
            child = self.children.get(key)
            exited = child is not None and child.poll() is not None
            if exited or (key in self.observed_running and not self._running(task)):
                if history.is_file():
                    return {key: json.loads(history.read_bytes())}
                error = task / "error.json"
                worker_log = task / "worker.log"
                reason = (json.loads(error.read_bytes())["message"] if error.exists() else
                          worker_log.read_bytes()[-1400:].decode("utf-8", "replace")
                          if worker_log.exists() else "未留下工作进程日志。")
                # Leave the original prompt ID available for recovery. A newly opened
                # client sees a missing history and a dead process and can submit again.
                status = f"（{child.returncode}）" if child is not None else ""
                raise ValueError(f"本地模型进程已退出{status}，未留下推理结果。{reason}")
            return {}
        if route == "/queue":
            running, pending = [], []
            for task in (self.directory / "jobs").glob("*"):
                if not (task / "history.json").is_file() and self._running(task):
                    queue = running if (task / "executing.json").is_file() else pending
                    queue.append([0, task.name])
                    self.observed_running.add(task.name)
            return {"queue_running": running, "queue_pending": pending}
        if route == "/free":
            # Each file worker already exits after its graph, releasing GPU memory.
            return {}
        raise ValueError(f"未知的本地模型操作：{route}")

    def _running(self, task):
        proc = self.children.get(task.name)
        if proc is not None:
            return proc.poll() is None
        lock_path = task / "alive.lock"
        if (task / "lease-ready").is_file():
            handle = claim_worker_file(lock_path)
            if handle is None:
                return True
            handle.close()
            return False
        pid_file = task / "worker.json"
        if pid_file.is_file():
            import psutil
            identity = json.loads(pid_file.read_bytes())
            try:
                return abs(psutil.Process(identity["pid"]).create_time() - identity["created"]) < .01
            except psutil.NoSuchProcess:
                return bool(identity.get("awaiting_lease") and
                            time.time() - (task / "request.json").stat().st_mtime < 15)
        # Covers a crash of the submitting process between Popen and registration.
        return time.time() - task.stat().st_mtime < 15

    def open(self, route, data=None, content_type="application/json", timeout=30):
        parts = urlsplit(route)
        if parts.path != "/view":
            return io.BytesIO(json.dumps(self.read(route, data, content_type)).encode())
        params = parse_qs(parts.query)
        kind = params.get("type", ["output"])[0]
        if kind not in {"input", "output"}:
            raise ValueError("未知的本地媒体目录。")
        root = (self.directory / kind).resolve()
        path = (root / params.get("subfolder", [""])[0] / params["filename"][0]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("媒体路径超出制作目录。")
        return path.open("rb")

    def upload(self, content, filename, mime):
        if Path(filename).name != filename or filename in {".", ".."}:
            raise ValueError("无效的本地输入文件名。")
        dest = self.directory / "input" / filename
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            if dest.read_bytes() != content:
                raise ValueError("同一输入文件名下已有不同内容。")
        else:
            temp = dest.with_name(f"{filename}.{uuid.uuid4().hex}.tmp")
            temp.write_bytes(content)
            os.replace(temp, dest)
        return filename
