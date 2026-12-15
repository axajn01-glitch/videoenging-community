import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

from videoengine import media


class ComfyJobResume(unittest.TestCase):
    graph = {"16": {"class_type": "SaveVideo", "inputs": {}}}
    output = {"filename": "test.mp4", "subfolder": "", "type": "output"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.record = self.root / "video-job.json"
        self.record.write_text(json.dumps({"prompt_id": "old-id", "state": "accepted"}), encoding="utf-8")
        (self.root / "video-workflow.json").write_text(json.dumps(self.graph), encoding="utf-8")
        self.api = Mock()
        self.history = {"status": {"completed": True, "status_str": "success"},
                        "outputs": {"16": {"images": [self.output]}}}

    def run_job(self):
        with patch.object(media.time, "sleep"):
            return media._job(self.api, self.graph, self.root, "video", 5, lambda _: None, output_node="16")

    def test_still_queued_and_history_race_keep_original_submission(self):
        for running in (True, False):
            with self.subTest(running=running):
                self.record.write_text('{"prompt_id":"old-id","state":"accepted"}', encoding="utf-8")
                self.api.reset_mock()
                self.api.read.side_effect = [{}, {"queue_running": [[1, "old-id"]] if running else [],
                                                  "queue_pending": []}, {"old-id": self.history}]
                self.assertEqual(self.run_job(), self.output)
                self.assertEqual([call.args[0] for call in self.api.read.call_args_list],
                                 ["/history/old-id", "/queue", "/history/old-id"])
                self.assertEqual(json.loads(self.record.read_text())["prompt_id"], "old-id")

    @patch.object(media, "_available_commit", return_value=900 * 1024**2)
    def test_low_commit_does_not_replace_or_resubmit_h3(self, memory):
        self.graph = {"16": {"inputs": {"filename_prefix": "workbench/h3"}}}
        (self.root / "video-workflow.json").write_text(json.dumps(self.graph), encoding="utf-8")
        before = self.record.read_bytes()
        self.api.read.side_effect = [{}, {"queue_running": [], "queue_pending": []}, {}]
        with self.assertRaisesRegex(RuntimeError, "未提交新的视频任务"):
            self.run_job()
        self.assertEqual(self.record.read_bytes(), before)
        self.assertFalse(any(c.args[0] == "/prompt" for c in self.api.read.call_args_list))
        self.api.read.side_effect = [{"old-id": self.history}]
        self.assertEqual(self.run_job(), self.output)
        memory.assert_called_once()

    def test_low_commit_preflight_only_blocks_new_h3_post(self):
        graph = {"16": {"inputs": {"filename_prefix": "workbench/h3"}}}
        record = self.root / "fresh-job.json"
        with patch.object(media, "_available_commit", return_value=1024**3):
            with self.assertRaisesRegex(RuntimeError, "2 GiB"):
                media._submit_job(self.api, graph, record)
            self.api.read.assert_not_called()
            self.assertFalse(record.exists())
        self.api.read.return_value = {"prompt_id": "new"}
        for available in (None, 2 * 1024**3):
            with patch.object(media, "_available_commit", return_value=available):
                self.assertEqual(media._submit_job(self.api, graph, record)["state"], "accepted")

    def test_service_restart_replaces_only_confirmed_missing_prompt(self):
        self.api.read.side_effect = [{}, {"queue_pending": [], "queue_running": []}, {},
                                     {"prompt_id": "replacement"}, {"replacement": self.history}]
        self.assertEqual(self.run_job(), self.output)
        calls = self.api.read.call_args_list
        self.assertEqual([c.args[0] for c in calls],
                         ["/history/old-id", "/queue", "/history/old-id", "/prompt", "/history/replacement"])
        self.assertEqual(json.loads(calls[3].args[1])["prompt"], self.graph)
        record = json.loads(self.record.read_text())
        self.assertEqual(record["previous_submissions"][0]["prompt_id"], "old-id")
        self.assertEqual(record["prompt_id"], "replacement")
        self.assertEqual(record["state"], "complete")

    def test_queue_unavailable_does_not_submit_another_job(self):
        self.api.read.side_effect = [{}, OSError("server not ready"), {"old-id": self.history}]
        self.assertEqual(self.run_job(), self.output)
        self.assertFalse(any(c.args[0] == "/prompt" for c in self.api.read.call_args_list))

    def test_confirmed_service_exit_ends_wait_without_replaying_or_discarding_job(self):
        self.api.runtime_process.poll.return_value = -1073741819
        self.api.read.side_effect = URLError(ConnectionRefusedError())
        with self.assertRaisesRegex(RuntimeError, "内存访问异常.*0xC0000005"):
            self.run_clock(self.api.read.side_effect, [], seconds=1800)
        self.api.read.assert_called_once_with("/history/old-id")
        job = json.loads(self.record.read_text())
        self.assertEqual(job["state"], "outcome_unconfirmed")
        self.assertEqual(job["service_exit"]["code"], 0xC0000005)
        self.assertEqual(job["prompt_id"], "old-id")
        self.api.runtime_process.poll.return_value = None
        self.api.read.side_effect = [{"old-id": self.history}]
        self.assertEqual(self.run_job(), self.output)

    def run_clock(self, replies, updates, seconds=45):
        clock = Mock()
        clock.now = 0
        clock.monotonic.side_effect = lambda: clock.now
        clock.sleep.side_effect = lambda delay: setattr(clock, "now", clock.now + delay)
        clock.time.return_value = 1234567
        self.api.read.side_effect = replies
        with patch.object(media, "time", clock):
            return media._job(self.api, self.graph, self.root, "video", seconds, updates.append, output_node="16")

    def test_disconnected_service_preserves_job_and_records_only_the_issue_category(self):
        updates = []
        with self.assertRaisesRegex(TimeoutError, "拒绝连接.*已保留工单"):
            self.run_clock(URLError(ConnectionRefusedError("private-path")), updates)
        job = json.loads(self.record.read_text())
        self.assertEqual(job["state"], "outcome_unconfirmed")
        self.assertEqual(job["prompt_id"], "old-id")
        self.assertNotIn("private-path", str(job))
        self.assertIn("拒绝连接", job["last_timeout"]["query_issue"])
        self.assertTrue(1 < job["last_timeout"]["consecutive_errors"] < 20)
        self.assertTrue(any("重查原工单" in s for s in updates))
        self.assertTrue(all(c.args[0] == "/history/old-id" for c in self.api.read.call_args_list))

    def test_reconnect_restores_wait_status_and_collects_original_result(self):
        updates = []
        replies = [TimeoutError()] * 8 + [{}, {"queue_running": [[1, "old-id"]], "queue_pending": []},
                                         {"old-id": self.history}]
        self.assertEqual(self.run_clock(replies, updates), self.output)
        self.assertIn("超时", updates[0])
        self.assertIn("正在等待本地视频任务完成", updates[-1])
        self.assertFalse(any(c.args[0] == "/prompt" for c in self.api.read.call_args_list))

    def test_pending_job_timeout_does_not_claim_service_failure(self):
        updates = []
        with self.assertRaisesRegex(TimeoutError, "^尚未收到本地任务"):
            self.run_clock([{}, {"queue_running": [[1, "old-id"]], "queue_pending": []}] + [{}]*60, updates)
        self.assertEqual(len(updates), 1)
        self.assertIn("0:30", updates[0])
        self.assertEqual(json.loads(self.record.read_text())["last_timeout"]["query_issue"], "")
