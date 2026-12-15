import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from videoengine.comfy_files import FileComfy


class FileQueueRecovery(unittest.TestCase):
    def test_reopen_reattaches_once_and_reports_process_death(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = FileComfy(root, [], {})
            reopened = FileComfy(root, [], {})
            key = str(uuid.uuid4())
            body = json.dumps({"prompt": {}, "prompt_id": key}).encode()
            task = root / "jobs" / key
            child_script = """
import sys, time
from pathlib import Path
from videoengine.comfy_files import claim_worker_file
task = Path(sys.argv[1])
while not task.is_dir():
    time.sleep(.01)
lease = claim_worker_file(task / "alive.lock")
assert lease is not None
(task / "lease-ready").touch()
time.sleep(30)
"""
            with subprocess.Popen([sys.executable, "-B", "-c", child_script, str(task)]) as proc:
                try:
                    with patch.object(first, "_start", return_value=proc) as start:
                        first.read("/prompt", body)
                        deadline = time.monotonic() + 5
                        while not (task / "lease-ready").exists() and time.monotonic() < deadline:
                            time.sleep(.01)
                        self.assertTrue((task / "lease-ready").exists())
                        self.assertEqual(reopened.read("/prompt", body), {"prompt_id": key})
                        self.assertEqual(reopened.read("/queue")["queue_pending"], [[0, key]])
                        (root / "jobs" / key / "executing.json").write_text("{}")
                        self.assertEqual(reopened.read("/queue")["queue_running"], [[0, key]])
                        start.assert_called_once()
                finally:
                    proc.terminate()
                    proc.wait(10)
            for client in (first, reopened):
                with self.assertRaisesRegex(ValueError, "未留下推理结果"):
                    client.read("/history/" + key)
            retried = FileComfy(root, [], {})
            self.assertEqual(retried.read("/queue"), {"queue_running": [], "queue_pending": []})
            self.assertEqual(retried.read("/history/" + key), {})
