"""Version handoff regressions. Only a temporary registry and file-only event loop."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from aiohttp import web

from videoengine.offline_loop import FileEventLoop
from videoengine.release_context import ReleaseSession


class ManagedPageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "创作工作区"
        self.home.mkdir()
        self.manifest = "a" * 64
        self.wid = "1" * 32
        env = patch.dict(os.environ, VIDEOENGINE_RELEASE_MANIFEST=self.manifest,
                         VIDEOENGINE_RELEASE_CHANNEL="stable", VIDEOENGINE_RELEASE_VERSION="A",
                         VIDEOENGINE_REGISTRY_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        loop = FileEventLoop()
        self.addCleanup(loop.close)
        self.wait = loop.run_until_complete
        self.unlock = Mock()
        self.session = ReleaseSession(self.home, self.wid, release_locks=self.unlock)
        self.activate()
        self.headers = {"X-Videoengine-Page": self.manifest, "X-Videoengine-Workspace": self.wid}
        self.handler = AsyncMock(return_value=web.Response(status=201))

    def activate(self, channel="stable", manifest=None):
        manifest = manifest or self.manifest
        record = dict(version="A", manifest=manifest, root=str(self.root),
                      workspace=str(self.home), slot="versions/" + manifest[:24], channel=channel)
        (self.root / (channel + ".json")).write_text(json.dumps(record), encoding="utf-8")
        return record

    def post(self, headers, path="/api/projects/p/messages", session=None):
        req = SimpleNamespace(method="POST", path=path, read=AsyncMock(), headers=headers)
        return self.wait((session or self.session).guard(req, self.handler))

    def test_legacy_missing_empty_and_wrong_headers_block_before_handler(self):
        for path in ("/api/projects", "/api/projects/p/messages", "/api/projects/p/reference", "/api/profiles"):
            for bad in ({}, *(dict(self.headers, **{key: value}) for key in self.headers for value in ("", "other")),
                        *({key: value} for key, value in self.headers.items())):
                with self.subTest(path=path, headers=bad):
                    reply = self.post(bad, path)
                    self.assertEqual(reply.status, 409)
                    self.assertEqual(json.loads(reply.body)["code"], "RELEASE_MISMATCH")
        self.handler.assert_not_called()

    def test_matching_identity_and_older_two_header_protocol(self):
        location = self.session.state()["workspace_location"]
        self.assertEqual(self.post(self.headers).status, 201)
        self.assertEqual(self.post({**self.headers, "X-Videoengine-Location": location}).status, 201)
        self.assertEqual(self.handler.await_count, 2)
        self.assertEqual(self.session.writes, 0)

    def test_restored_copy_sharing_id_cannot_receive_stale_writes_or_draft(self):
        copy = ReleaseSession(self.root / "副本", self.wid)
        headers = {**self.headers, "X-Videoengine-Location": copy.location}
        self.assertEqual(self.post(headers).status, 409)
        req = SimpleNamespace(headers=headers, content_type="application/json",
                              json=AsyncMock(return_value=dict(target=self.manifest, workspace_id=self.wid)))
        with self.assertRaises(web.HTTPConflict):
            self.wait(self.session.open_target(req))
        self.handler.assert_not_called()

    def test_upgrade_cannot_reactivate_old_channel_by_selecting_preview(self):
        self.activate("preview")
        self.activate("stable", "b" * 64)
        self.assertEqual(self.post(self.headers).status, 409)
        self.assertEqual(self.post({**self.headers, "X-Videoengine-Target": self.manifest}).status, 409)
        self.handler.assert_not_called()

    def test_recovery_migration_and_development_compatible(self):
        for path in ("/api/recovery/migrate", "/api/recovery/locate", "/api/recovery/backup"):
            self.assertEqual(self.post({}, path).status, 201)
        with patch.dict(os.environ, VIDEOENGINE_RELEASE_MANIFEST=""):
            dev = ReleaseSession(self.home, self.wid)
            self.assertFalse(dev.state()["managed"])
            self.assertEqual(self.post({}, session=dev).status, 201)

    def test_upgrade_inspection_distinguishes_active_work_from_finished_tasks(self):
        task = Mock()
        self.session.workspace = SimpleNamespace(tasks=[task])
        task.done.return_value = False
        self.assertIs(self.session.state()["busy"], True)
        task.done.return_value = True
        self.assertIs(self.session.state()["busy"], False)
        self.session.writes = 1
        self.assertIs(self.session.state()["busy"], True)

    def test_busy_retirement_blocked_then_locks_handed_off_once(self):
        target = self.activate("stable", "b" * 64)
        request = SimpleNamespace(content_type="application/json", json=AsyncMock(return_value={
            "workspace": str(self.home), "target": target["manifest"]}))
        self.session.writes = 1
        with self.assertRaises(web.HTTPConflict):
            self.wait(self.session.retire(request))
        self.unlock.assert_not_called()
        self.session.writes = 0
        for _ in range(2):
            self.assertEqual(self.wait(self.session.retire(request)).status, 200)
        self.unlock.assert_called_once_with()
        self.assertEqual(self.post({}, "/api/recovery/backup").status, 409)

    def test_target_requires_matching_live_path_identity_and_channel(self):
        record = self.activate()
        (self.root / "server.json").write_text('{"port": 8200}', encoding="utf-8")
        client = MagicMock()
        response = client.get.return_value.__aenter__.return_value
        response.status = 200
        identity = self.session.state()

        def find(**changes):
            response.json = AsyncMock(return_value={**identity, **changes})
            return self.wait(self.session.service_url(record, client))

        self.assertEqual(find(), "http://127.0.0.1:8200/")
        self.assertIsNone(find(workspace_id="different"))
        self.assertIsNone(find(managed=False))
        self.assertIsNone(find(running={**identity["running"], "channel": "preview"}))
        with self.assertRaises(web.HTTPConflict):
            find(workspace=str(self.root / "备份副本"))

    def test_channel_handoff_restored_home_uses_registered_path_and_returns_live_id(self):
        # PowerShell sends target + workspace, no browser identity headers.
        restored = ReleaseSession(self.root / "已恢复", self.wid, requested=self.home, release_locks=self.unlock)
        target = self.activate("stable", "b" * 64)
        req = SimpleNamespace(path="/api/release/retire", method="POST", headers={},
                              content_type="application/json", json=AsyncMock(return_value={
                                  "workspace": target["workspace"], "target": target["manifest"]}))
        reply = self.wait(restored.guard(req, restored.retire))
        self.assertEqual(reply.status, 200)
        self.assertEqual(json.loads(reply.body), {"retired": True, "workspace_id": self.wid})
        self.unlock.assert_called_once_with()

    def test_preview_cannot_retire_running_stable(self):
        target = self.activate("preview", "b" * 64)
        req = SimpleNamespace(content_type="application/json", json=AsyncMock(return_value={
            "workspace": target["workspace"], "target": target["manifest"]}))
        with self.assertRaises(web.HTTPConflict):
            self.wait(self.session.retire(req))
        self.unlock.assert_not_called()
        self.assertTrue(self.session.state()["current"])
