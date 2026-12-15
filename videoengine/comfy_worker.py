"""Execute one local file request with ComfyUI's own queue and prompt worker."""

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
import traceback


async def execute(server, task):
    payload = json.loads((task / "request.json").read_bytes())
    key = payload["prompt_id"]
    graph = payload["prompt"]
    server.node_replace_manager.apply_replacements(graph)
    import execution
    valid, error, outputs, node_errors = await execution.validate_prompt(key, graph, None)
    if not valid:
        raise RuntimeError(f"Invalid workflow: {error}, {node_errors}")
    server.prompt_queue.put((0, key, graph, {"client_id": payload.get("client_id", key)}, outputs, {}))
    while True:
        result = server.prompt_queue.get_history(prompt_id=key).get(key)
        if result is not None:
            return result
        await asyncio.sleep(.35)


def main():
    task, mode = Path(sys.argv[1]), sys.argv[2]
    sys.argv = sys.argv[3:]
    sys.path.insert(0, str(Path(sys.argv[0]).parent))
    sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
    from videoengine.comfy_files import claim_worker_file
    from videoengine.offline_loop import install
    from videoengine.recovery import write_json
    import psutil
    # Process enumeration can be isolated between desktop sessions even when
    # both can access project files. The OS releases this lease on hard kill.
    lease = claim_worker_file(task / "alive.lock")
    if lease is None:
        raise RuntimeError("This model job already has a live worker")
    (task / "lease-ready").touch()
    write_json(task / "worker.json", {"pid": os.getpid(), "created": psutil.Process().create_time()})
    install()
    reservation = None
    try:
        if mode == "execute":
            # Multiple workbenches sharing the same file services use one GPU.
            # SQLite releases this reservation if the worker is terminated.
            root = Path(sys.argv[sys.argv.index("--base-directory") + 1]).parent
            reservation = sqlite3.connect(root / "device.sqlite3", timeout=3600)
            reservation.execute("BEGIN EXCLUSIVE")
            write_json(task / "executing.json", {"pid": os.getpid()})
        # Comfy's script entry point configures the CUDA allocator before PyTorch
        # is imported. Preserve that startup order when running without its listener.
        import comfy.options
        comfy.options.enable_args_parsing()
        import cuda_malloc
        import main as comfy
        comfy.cuda_malloc = cuda_malloc
        # Comfy clears its temp directory on startup. A resumed workbench may
        # inspect its runtime while an earlier worker is still finishing a graph.
        comfy.folder_paths.set_temp_directory(str(task / "temp"))
        loop, server, _ = comfy.start_comfyui()
        if mode == "inspect":
            # Call the same ComfyUI read-only handlers without opening a listening socket.
            routes = {route.path: route.handler for route in server.routes if hasattr(route, "path")}
            info = {}
            for name in ("/system_stats", "/object_info"):
                response = loop.run_until_complete(routes[name](None))
                info[name] = json.loads(response.body)
            write_json(task / "metadata.json", info)
        else:
            history = loop.run_until_complete(execute(server, task))
            write_json(task / "history.json", history)
    except BaseException as exc:
        traceback.print_exc()
        if mode == "execute":
            write_json(task / "error.json", {"message": str(exc), "type": type(exc).__name__})
        return 1
    finally:
        if reservation is not None:
            reservation.close()
        lease.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
