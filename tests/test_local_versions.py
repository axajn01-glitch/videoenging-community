"""Isolated controller fixtures. Never use a real launcher, service or user data."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from videoengine import local_versions as lv


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    path.write_bytes(data)
    return sha256(data).hexdigest()


class LocalVersions(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "base"
        self.work = self.root / "work"
        self.registry = self.root / "control"
        self.link = self.root / "programs/VIDEOENGINE.lnk"
        self.wid = "a" * 32
        self.payload = b"verified public entry"
        self.source = self.work / "choice/src/videoengine/local_versions.py"
        save(self.source, self.payload)
        self.ui = lv.Versions(self.source, self.registry, self.link)
        self.workspace = self.db / "workspace"
        self.pointer = self.db / "recovery/active.json"
        save(self.workspace / "workspace-id.json", {"id": self.wid})
        save(self.workspace / "workspace.sqlite3", b"saved project")
        save(self.pointer, {"home": str(self.workspace), "id": self.wid})
        self.cache = self.db / "versions" / ("3" * 24) / "cache"
        self.cache.mkdir(parents=True)
        # Neither lexicographic order nor the release label determines the route.
        self.first = self.stage("archive", "start", "0" * 64)
        self.old = self.stage("zlatest", "archive", self.first["manifest"])
        self.new = self.stage("choice", "zlatest", self.old["manifest"])
        self.select(self.new)
        self.patches = []
        for feature in (patch.object(lv, "_live", side_effect=lambda port: self.state),
                        patch.object(lv.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
                        redirect_stdout(io.StringIO())):
            self.patches.append(feature.__enter__())
            self.addCleanup(feature.__exit__, None, None, None)
        self.run_task = self.patches[1]
        self.pin = self.ui.bind(self.new["manifest"])
        self.catalog = self.ui.load(self.pin)

    def stage(self, name, previous, predecessor):
        folder = self.work / name
        stage = folder / "stable"
        entry = folder / "src/installer/entry"
        for module in (entry / "entry_txn.py", entry / "daily.py", stage / "daily_local.py"):
            save(module, b"pass")
        save(stage / "stable.py", (
            f"BASE = Path(r'{self.db}')\nWID = '{self.wid}'\n"
            f"PREVIOUS = WORK/'{previous}/stable'\nA1 = '{predecessor}'\n"
        ).encode())
        app = save(stage / "app.zip", name.encode())
        commit = sha256(name.encode()).hexdigest()[:40]
        payload_hash = sha256(self.payload).hexdigest()
        version = "1.6.6-local." + commit[:7]
        data = dict(channel="stable", source_commit=commit, application_commit=commit, source_tree=commit, version=version,
                    app_sha256=app, predecessor=predecessor, launcher=payload_hash,
                    members={"videoengine/local_versions.py": payload_hash},
                    scripts={"open.ps1":payload_hash,"channels.ps1":payload_hash},
                    shared_runtime="1"*64, shared_manifest="3"*64)
        key = save(stage / "local-manifest.json", data)
        home = self.root / ("videoenging-" + key[:16])
        slot_name = "versions/" + key[:24]
        slot = home / slot_name
        save(slot / "local-manifest.json", data)
        save(slot / "app/videoengine/local_versions.py", self.payload)
        for item in ("VIDEOENGINE.exe", "installer/open.ps1", "installer/channels.ps1"):
            save(home / item, self.payload)
        active = dict(version=version,channel="stable",manifest=key,slot=slot_name,workspace=str(self.workspace),
                      recovery=str(self.db / "recovery"),cache=str(self.cache),gpu_uuid="local",profile="standard")
        save(home / "active.json", active)
        save(slot / "install-receipt.json", dict(active,root=str(slot),application_commit=commit,
                                                shared_manifest=data["shared_manifest"],shared_runtime=data["shared_runtime"]))
        save(self.root / ("entry-backup-" + key[:16]) / "new.lnk", key.encode())
        rows = [dict(action="activate"), dict(event="package_verified", commit=commit, tree=commit, app_sha256=app),
                dict(event="completed",manifest=key,version=version),dict(event="exit",code=0)]
        digest = save(stage / "receipt-01.log", b"\n".join(json.dumps(row).encode() for row in rows))
        save(folder / "qa/sync/local-handoff.json",dict(actual_entry=True,manifest=key,source_commit=commit,
             version=version,app_sha256=app,receipt="receipt-01.log",receipt_sha256=digest))
        return dict(active,root=str(home),initialized=True)

    def select(self, current):
        running = dict(current,port=12080,process=24,started="12")
        save(self.registry / "stable.json", current)
        save(self.registry / "running-stable.json", running)
        save(Path(current["root"]) / "server.json", running)
        save(self.link,current["manifest"].encode())
        self.state = dict(managed=True,current=True,retired=False,busy=False,workspace_id=self.wid,
                          workspace=str(self.workspace),running=current,required=current)

    def dispatch(self, *answers):
        sequence = iter(answers)
        return self.ui.dispatch(self.catalog, "menu", lambda _: next(sequence))

    def test_check_is_readonly_and_unambiguous(self):
        save(self.registry / "preview.json", self.old)
        save(self.work / "other/stable/stable.py", b"not a trusted installation")
        self.assertEqual(self.ui.dispatch(self.catalog, "check"), 0)
        self.assertEqual(self.ui.inspect(self.catalog)[1:], (self.new,self.old))
        self.run_task.assert_not_called()

    def test_verify_dispatches_only_current(self):
        self.assertEqual(self.ui.dispatch(self.catalog, "verify"), 0)
        self.assertEqual(self.run_task.call_args.args[0][-3:],
                         [str(self.work / "choice/stable/stable.py"), "verify", self.new["manifest"]])

    def test_cancel_and_stale_confirmation(self):
        for answers in [("",), ("2", ""), ("2", "yes"), ("rollback",)]:
            self.assertEqual(self.dispatch(*answers), 0)
        def confirm(prompt):
            if "确认回退" in prompt:
                self.select(self.old)
                return "回退"
            return "2"
        with self.assertRaises(lv.Blocked):
            self.ui.dispatch(self.catalog, "menu", confirm)
        self.run_task.assert_not_called()

    def test_isolated_rollback_and_follow_new_pointer(self):
        def fake(argv, **kwargs):
            self.assertEqual(argv[-1], self.new["manifest"])
            if argv[-2] == "rollback":
                self.select(self.old)
            return SimpleNamespace(returncode=0)
        self.run_task.side_effect = fake
        self.assertEqual(self.dispatch("2","回退"), 0)
        self.assertEqual([call.args[0][-2] for call in self.run_task.call_args_list], ["verify","rollback"])
        self.assertEqual(self.ui.inspect(self.catalog)[1:], (self.old,self.first))
        self.assertEqual((self.workspace / "workspace.sqlite3").read_bytes(), b"saved project")

    def test_failed_verification_and_false_success_cannot_report_rollback(self):
        self.run_task.return_value = SimpleNamespace(returncode=2)
        self.assertEqual(self.dispatch("2","回退"), 2)
        self.run_task.assert_called_once()
        self.run_task.return_value = SimpleNamespace(returncode=0)
        with self.assertRaises(lv.Blocked):
            self.dispatch("2","回退")

    def test_tampered_script_manifest_backup_or_missing_slot(self):
        for path in (self.work / "choice/stable/stable.py", self.work / "choice/src/installer/entry/daily.py",
                     self.work / "zlatest/stable/app.zip", self.work / "zlatest/qa/sync/local-handoff.json",
                     self.link, self.pointer, Path(self.old["root"]) / self.old["slot"] / "local-manifest.json",
                     Path(self.new["root"]) / self.new["slot"] / "app/videoengine/local_versions.py"):
            with self.subTest(file=path):
                raw = path.read_bytes()
                save(path,b"{}")
                with self.assertRaises((ValueError,KeyError,OSError)):
                    self.dispatch("2","回退")
                save(path, raw)
        plain = lv._plain
        def unavailable(path):
            if path.is_relative_to(self.old["root"]):
                raise FileNotFoundError("offline drive")
            return plain(path)
        with patch.object(lv, "_plain", side_effect=unavailable), self.assertRaises(FileNotFoundError):
            self.dispatch("2","回退")
        self.run_task.assert_not_called()

    def test_wrong_channel_slot_workspace_busy_or_missing_disk(self):
        for patching in [dict(channel="preview"),dict(slot="versions/false"),dict(workspace="other"),
                         dict(manifest=self.new["manifest"][:24]+"f"*40)]:
            with self.subTest(change=patching):
                save(self.registry / "stable.json",dict(self.new,**patching))
                with self.assertRaises(lv.Blocked):
                    self.dispatch("2","回退")
        save(self.registry / "stable.json",self.new)
        for changes in [dict(busy=True),dict(retired=True),dict(required=self.old),dict(workspace_id="other")]:
            with self.subTest(change=changes), patch.dict(self.state,changes), self.assertRaises(lv.Blocked):
                self.dispatch("2","回退")
        save(self.registry / "stable-pending.json",{})
        with self.assertRaises(lv.Blocked):
            self.dispatch("2","回退")
        self.run_task.assert_not_called()

    def test_foreign_catalog_and_prefix_are_rejected(self):
        with self.assertRaises(lv.Blocked):
            self.ui.load(self.pin[:16])
        save(self.ui.index / (self.pin+".json"), {"entry":"untrusted"})
        with self.assertRaises(lv.Blocked):
            self.ui.load(self.pin)
        self.run_task.assert_not_called()
