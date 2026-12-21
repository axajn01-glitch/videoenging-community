from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web
from videoengine.app import Workspace
from videoengine import recovery_web
from videoengine.recovery import DB, MigrationRequired, NewerFormat, Recovery, RecoveryError, digest


class WorkspaceRecovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.home = self.root / "original"
        self.store = Recovery(self.root / "storage")
        self.w = Workspace(self.home, self.store)
        self.asset = self.home / "projects" / "p1" / "references" / "image.png"
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"owned fixture data")
        with self.w.db() as db:
            db.execute(
                "INSERT INTO projects(id,owner,title,status,updated) VALUES('p1','default','已有作品','draft','today')"
            )
            self.w.register(db, "p1", self.asset, "upload", "image.png")
        self.point = self.w.checkpoint("test")
        self.assertIsNotNone(self.point)

    async def test_missing_database_does_not_recreate_at_runtime_or_on_start(self):
        path = self.home / DB
        path.rename(self.home / "held.db")
        with self.assertRaises(RecoveryError):
            with self.w.db():
                pass
        with self.assertRaises(RecoveryError):
            Workspace(self.home, self.store)
        self.assertFalse(path.exists())

    async def test_corrupt_or_replaced_database_is_preserved(self):
        path = self.home / DB
        path.write_bytes(b"deliberately invalid SQLite in isolated test")
        with self.assertRaises(RecoveryError):
            Workspace(self.home, self.store)
        self.assertEqual(
            path.read_bytes(), b"deliberately invalid SQLite in isolated test"
        )
        other = Workspace(self.root / "other")
        path.write_bytes((other.home / DB).read_bytes())
        with self.assertRaisesRegex(RecoveryError, "身份不符"):
            Workspace(self.home, self.store)

    async def test_renamed_directory_needs_matching_id(self):
        moved = self.root / "moved"
        self.home.rename(moved)
        with self.assertRaises(RecoveryError):
            self.store.preflight(self.home, self.w.wid)
        self.assertFalse(self.home.exists())
        self.assertEqual(
            self.store.preflight(moved, self.w.wid), (self.w.wid, "existing")
        )

    async def test_browser_locates_moved_directory_and_refuses_unrelated_database(self):
        other = Workspace(self.root / "unrelated")
        moved = self.root / "renamed"
        self.home.rename(moved)
        restart = []
        client = TestClient(
            TestServer(
                self.w.application(lambda: restart.append(True)), host="127.0.0.1"
            )
        )
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.assertIn("原工作区不可用", await (await client.get("/")).text())
        wrong = await client.post(
            "/api/recovery/locate", json={"path": str(other.home)}
        )
        self.assertEqual(wrong.status, 409)
        self.assertFalse(self.home.exists())
        ok = await client.post("/api/recovery/locate", json={"path": str(moved)})
        self.assertEqual(ok.status, 200)
        self.assertEqual(self.store.active()["home"], str(moved))
        self.assertEqual(restart, [True])

    async def test_corrupted_db_restore_in_ui_preserves_original(self):
        (self.home / DB).write_bytes(b"damaged source for isolated test")
        before = digest(self.home / DB)
        client = TestClient(
            TestServer(self.w.application(lambda: None), host="127.0.0.1")
        )
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.assertEqual((await client.get("/api/projects")).status, 503)
        self.assertIn("原工作区不可用", await (await client.get("/")).text())
        body = {"point": self.point["point"], "path": str(self.home)}
        self.assertEqual(
            (await client.post("/api/recovery/restore", json=body)).status, 409
        )
        restored = self.root / "after-corruption"
        body["path"] = str(restored)
        self.assertEqual(
            (await client.post("/api/recovery/restore", json=body)).status, 200
        )
        self.assertEqual(digest(self.home / DB), before)
        with Workspace(restored, self.store).db() as db:
            self.assertEqual(
                db.execute("SELECT title FROM projects WHERE id='p1'").fetchone()[0],
                "已有作品",
            )

    async def test_explicit_new_workspace_keeps_old_files_and_points(self):
        (self.home / DB).rename(self.root / "held-original")
        client = TestClient(
            TestServer(self.w.application(lambda: None), host="127.0.0.1")
        )
        await client.start_server()
        self.addAsyncCleanup(client.close)
        new = self.root / "new"
        response = await client.post("/api/recovery/new", json={"path": str(new)})
        self.assertEqual(response.status, 200)
        self.assertNotEqual(self.store.active()["id"], self.w.wid)
        self.assertTrue(self.asset.is_file())
        self.assertFalse((self.home / DB).exists())
        self.assertIn(self.point["point"], self.store.points(self.w.wid))

    async def test_invalid_point_does_not_hide_other_points_or_break_startup(self):
        with self.w.db() as db:
            db.execute("INSERT INTO jobs VALUES('j1','p1','{}',NULL,'complete',NULL,'now')")
        wid = self.w.wid
        broken = {}
        for kind in ("time", "version", "counts", "files", "db_sha256", "workspace", "array", "partial"):
            data = self.w.checkpoint("fixture", "j1")
            point = data["point"]
            path = self.store.root / "points" / wid / point / "manifest.json"
            value = "{" if kind == "partial" else json.dumps([] if kind == "array" else dict(data, **{kind: True}))
            path.write_text(value, encoding="utf8")
            broken[point] = (path, digest(path))
            target = self.root / ("copy-" + kind)
            with self.assertRaises(RecoveryError):
                self.store.restore(wid, point, target)
            self.assertFalse(target.exists())
            self.assertFalse(self.store.contains_job(wid, point, "j1"))

        reopened = Workspace(self.home, self.store)
        self.assertEqual(reopened.wid, wid)
        latest = self.store.points(wid)[0]
        self.assertNotIn(latest, broken)
        self.assertTrue(self.store.contains_job(wid, latest, "j1"))
        page = recovery_web.attach(web.Application(), self.store, self.home, wid, problem="fixture")
        body = (await page(None)).text
        self.assertIn(self.point["point"], body)
        for point, (path, original) in broken.items():
            self.assertIn(f"<option disabled>{point}", body)
            self.assertEqual(digest(path), original)
        recovered = self.store.restore(wid, self.point["point"], self.root / "older")
        self.assertEqual(digest(recovered / self.asset.relative_to(self.home)), digest(self.asset))

    async def test_restore_consistency_and_bad_or_missing_blob(self):
        point = self.point["point"]
        target = self.store.restore(self.w.wid, point, self.root / "copy")
        self.assertEqual(
            digest(target / self.asset.relative_to(self.home)), digest(self.asset)
        )
        with self.assertRaises(RecoveryError):
            self.store.restore(self.w.wid, point, target)
        sha = digest(self.asset)
        blob = self.store.root / "objects" / sha
        blob.write_bytes(b"invalid")
        with self.assertRaisesRegex(RecoveryError, "image.png"):
            self.store.restore(self.w.wid, point, self.root / "broken")
        blob.unlink()
        with self.assertRaisesRegex(RecoveryError, "image.png"):
            self.store.restore(self.w.wid, point, self.root / "broken")
        self.assertFalse((self.root / "broken").exists())
        self.assertEqual(digest(self.asset), sha)

    async def test_missing_asset_names_exact_file_and_keeps_last_good_point(self):
        self.asset.unlink()
        with self.assertRaisesRegex(RecoveryError, "image.png"):
            Workspace(self.home, self.store)
        with self.assertLogs(level="ERROR"):
            self.assertIsNone(self.w.checkpoint("broken"))
        self.assertEqual(self.store.points(self.w.wid)[0], self.point["point"])

    async def test_legacy_upgrade_point_precedes_identity_change(self):
        with self.w.db() as db:
            db.execute("UPDATE workspace_identity SET schema_version=0")
        before = digest(self.home / DB)
        with self.assertRaises(MigrationRequired) as blocked:
            Workspace(self.home, self.store)
        app = web.Application()
        recovery_web.attach(app, self.store, self.home, self.w.wid, problem=blocked.exception)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        page = await (await client.get("/")).text()
        self.assertIn("备份并迁移", page)
        self.assertIn("已有作品", page)
        self.assertEqual(digest(self.home / DB), before)
        resp = await client.post("/api/recovery/migrate", json={"workspace": self.w.wid})
        self.assertEqual(resp.status, 200, await resp.text())
        Workspace(self.home, self.store)
        versions = []
        for pid in self.store.points(self.w.wid):
            folder, info = self.store.manifest(self.w.wid, pid)
            if info["reason"].endswith("结构升级前"):
                with closing(sqlite3.connect(folder / DB)) as db:
                    versions.append(
                        db.execute(
                            "SELECT schema_version FROM workspace_identity"
                        ).fetchone()[0]
                    )
        self.assertIn(0, versions)

    async def test_migration_failure_restores_transaction_and_leaves_usable_snapshot(self):
        with self.w.db() as db:
            db.execute("UPDATE workspace_identity SET schema_version=0")
            db.execute("""CREATE TRIGGER inject_migration_failure BEFORE UPDATE OF schema_version ON workspace_identity
                          BEGIN SELECT RAISE(ABORT,'interrupted test conversion'); END""")
        prior = digest(self.home / DB)
        with self.assertRaisesRegex(RecoveryError, "已回滚"):
            self.store.migrate(self.home, self.w.wid)
        self.assertEqual(digest(self.home / DB), prior)
        point = self.store.points(self.w.wid)[0]
        recovered = self.store.restore(self.w.wid, point, self.root / "before-upgrade")
        with closing(sqlite3.connect(recovered / DB)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM workspace_identity").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT title FROM projects WHERE id='p1'").fetchone()[0], "已有作品")
        self.assertEqual((recovered / self.asset.relative_to(self.home)).read_bytes(), self.asset.read_bytes())

    async def test_newer_format_rejects_writes_and_offers_readonly_view(self):
        with self.w.db() as db:
            db.execute("UPDATE workspace_identity SET schema_version=99")
        before = digest(self.home / DB)
        with self.assertRaises(NewerFormat):
            with self.w.db() as db:
                db.execute("UPDATE projects SET title='wrong'")
        with self.assertRaises(NewerFormat) as exc:
            Workspace(self.home, self.store)
        app = web.Application()
        recovery_web.attach(app, self.store, self.home, self.w.wid, problem=exc.exception)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        page = await (await client.get("/")).text()
        self.assertIn("只读查看工作区", page)
        self.assertIn("已有作品", page)
        denied = await client.post("/api/projects", json={"title": "wrong"})
        self.assertGreaterEqual(denied.status, 400)
        self.assertEqual(digest(self.home / DB), before)

    async def test_new_version_after_restore_creates_backup_and_preserves_old_data(
        self,
    ):
        target = self.store.restore(
            self.w.wid, self.point["point"], self.root / "restored"
        )
        self.store.select(target, self.w.wid)
        recovered = Workspace(target, self.store)
        client = TestClient(TestServer(recovered.application(), host="127.0.0.1"))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        state = await (await client.get("/api/profiles")).json()
        consent = await client.post(
            "/api/terms", headers={"Origin": str(client.make_url("/").origin())},
            json={"profile": state["active"], "version": state["terms"]["version"],
                  "accept": True, "territory": "allowed", "rights": True},
        )
        self.assertEqual(consent.status, 200)
        self.assertIs((await consent.json())["accepted"], True)
        with recovered.db() as db:
            db.execute(
                "UPDATE projects SET outline='Test',shots='[\"one\"]',status='awaiting' WHERE id='p1'"
            )
        plan = {
            "script": "script",
            "segments": ["one"],
            "shots": [
                {"title": "one", "visual_prompt": "image", "motion_prompt": "motion"}
            ],
        }

        def render(shot, dest, reference, progress):
            items = {
                k: k + ".bin" for k in ("reference", "first_frame", "video", "receipt")
            }
            for name in items.values():
                (dest / name).write_bytes(name.encode())
            return items

        with (
            patch("videoengine.planner.plan", return_value=plan),
            patch("videoengine.media.render", side_effect=render),
        ):
            res = await client.post(
                "/api/projects/p1/messages",
                json={"text": "按这个拍", "request_id": "test"},
            )
            self.assertEqual(res.status, 202)
            import asyncio

            await asyncio.gather(*tuple(recovered.tasks))
        latest = self.store.points(self.w.wid)[0]
        _, manifest = self.store.manifest(self.w.wid, latest)
        self.assertEqual(manifest["reason"], "制作版本完成")
        self.assertEqual(manifest["counts"]["assets"], 5)
        self.assertEqual(
            manifest["files"][self.asset.relative_to(self.home).as_posix()],
            digest(self.asset),
        )
        self.assertTrue(
            self.store.contains_job(self.w.wid, latest, manifest["version"])
        )
