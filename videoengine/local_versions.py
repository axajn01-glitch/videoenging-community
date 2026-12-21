"""Content-addressed dispatcher for the installed Windows daily channel.

Run from the verified delivery checkout with the system Python (-IBX utf8).
The maintainer binds a completed handoff once. The local shortcut carries the
digest of that index. No path or command comes from the menu or the network.
"""
import argparse
from contextlib import closing
import ctypes
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import subprocess
import sys


class Blocked(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Blocked(message)


def _key(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value), "需要完整清单摘要。")
    return value


def _plain(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, "路径与原位置不符，请核对安装盘。")
    return path


def _read(path, expected=None):
    data = _plain(path).read_bytes()
    if expected is not None:
        require(sha256(data).hexdigest() == _key(expected), "摘要不符，保留原版本。")
    return data


def _json(path, expected=None):
    return json.loads(_read(path, expected).decode("utf-8-sig"))


def _sha(path):
    return sha256(_read(path)).hexdigest()


def _location(number):
    target = ctypes.create_unicode_buffer(32768)
    require(ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, target) == 0,
            "无法核对当前 Windows 用户的安装目录。")
    return _plain(Path(target.value))


def _live(port):
    require(type(port) is int and 0 < port <= 65535, "服务端口记录有误。")
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
        client.request("GET", "/api/release")
        response = client.getresponse()
        require(response.status == 200, "无法核对当前运行服务。")
        return json.loads(response.read(65536))


def _release(folder, manifest):
    """Check a specific recorded activation, never select by name, date or prefix."""
    stage = folder / "stable"
    meta = _json(stage / "local-manifest.json", manifest)
    proof = folder / "qa/sync/local-handoff.json"
    handoff = _json(proof)
    require(meta["channel"] == "stable" and handoff["actual_entry"] is True
            and handoff["manifest"] == manifest and handoff["version"] == meta["version"]
            and handoff["source_commit"] == meta["source_commit"] == meta["application_commit"]
            and handoff["app_sha256"] == meta["app_sha256"]
            and re.fullmatch(r"receipt-[0-9-]+\.log", handoff["receipt"]),
            "正式清单与接管回执不一致。")
    rows = _read(stage / handoff["receipt"], handoff["receipt_sha256"]).splitlines()
    events = [json.loads(row) for row in rows]
    start, end, done = events[0], events[-2], events[-1]
    packages = [e for e in events if e.get("event") == "package_verified"]
    require(len(packages) == 1 and packages[0]["commit"] == meta["source_commit"]
            and packages[0]["tree"] == meta["source_tree"]
            and packages[0]["app_sha256"] == meta["app_sha256"], "应用与已核验的接管包不符。")
    require(start["action"] == "activate" and end["event"] == "completed"
            and end["manifest"] == manifest and end["version"] == meta["version"]
            and done["event"] == "exit" and done["code"] == 0, "原版未完成接管。")
    # Read the previous controller's declared pair as data, without importing it.
    script = _read(stage / "stable.py").decode("utf-8")
    previous = re.search(r"^PREVIOUS\s*=\s*WORK/'([a-z0-9_-]+)/stable'\s*$", script, re.M)
    base = re.search(r"^BASE\s*=\s*Path\(r'([^']+)'\)\s*$", script, re.M)
    wid = re.search(r"^WID\s*=\s*'([a-f0-9]{32})'\s*$", script, re.M)
    old = re.search(r"^A1\s*=\s*'([a-f0-9]{64})'\s*$", script, re.M)
    require(previous and base and wid and old and old[1] == _key(meta["predecessor"]),
            "版本维护脚本与回退清单不匹配。")
    entry = folder / "src/installer/entry"
    # stable.py places its own directory ahead of the verified entry helpers.
    require(not any((stage / stem).exists() or any(stage.glob(stem + ".*"))
                    for stem in ("daily", "entry_txn")), "维护目录中有同名入口。")
    backup = Path(base[1]).parent / ("entry-backup-" + manifest[:16]) / "new.lnk"
    pins = [_sha(p) for p in (stage / "stable.py", stage / "daily_local.py", backup,
                              entry / "entry_txn.py", entry / "daily.py", proof)]
    return dict(folder=folder.name, previous=previous[1], pins=pins), meta, Path(base[1]), wid[1]


def _installation(base, manifest, meta):
    root = base.parent / ("videoenging-" + manifest[:16])
    slot = root / "versions" / manifest[:24]
    active = _json(root / "active.json")
    record = _json(slot / "install-receipt.json")
    require(active["manifest"] == manifest and active["channel"] == "stable"
            and active["version"] == meta["version"] and active["slot"] == "versions/" + manifest[:24]
            and record["application_commit"] == meta["source_commit"] and Path(record["root"]) == slot
            and all(record[k] == active[k] for k in ("manifest", "channel", "slot", "version", "workspace",
                                                     "recovery", "cache", "profile", "gpu_uuid"))
            and all(record[k] == meta[k] for k in ("shared_runtime", "shared_manifest")),
            "安装槽、设备或安装回执不匹配。")
    require(Path(active["workspace"]) == base / "workspace" and Path(active["recovery"]) == base / "recovery"
            and Path(active["cache"]) == base / "versions" / meta["shared_manifest"][:24] / "cache",
            "工作区或共享缓存已迁移，停止操作。")
    _read(slot / "local-manifest.json", manifest)
    _read(root / "VIDEOENGINE.exe", meta["launcher"])
    for name in ("open.ps1", "channels.ps1"):
        _read(root / "installer" / name, meta["scripts"][name])
    code = _plain(slot / "app")
    members = {f.relative_to(code).as_posix(): _sha(f) for f in code.rglob("*") if f.is_file()}
    require(members == meta["members"], "已安装的应用文件不完整或内容已改变。")
    return dict(active, root=str(root), initialized=True)


class Versions:
    def __init__(self, source, registry, menu):
        self.source = _plain(source)
        self.work = source.parents[3]
        self.index = self.work.parent / "maintenance"
        self.registry, self.menu = registry, menu

    def bind(self, expected):
        """During delivery, pin the verified installation and its recorded lineage."""
        folder, key = self.source.parents[2], _key(expected)
        newest = _json(folder / "stable/local-manifest.json", key)
        require(newest["members"]["videoengine/local_versions.py"] == _sha(self.source),
                "入口与安装清单不同。")
        catalog = dict(entry=_sha(self.source), releases={})
        releases = catalog["releases"]
        # Only the selected pair is required. An older, unavailable archive
        # cannot authorise further rollbacks or invalidate an unrelated update.
        while (folder / "qa/sync/local-handoff.json").is_file():
            require(key not in releases, "版本记录出现循环。")
            try:
                row, meta, _, _ = _release(folder, key)
            except (OSError, KeyError, TypeError, ValueError, IndexError):
                if len(releases) < 2:
                    raise
                break
            releases[key] = row
            key, folder = meta["predecessor"], self.work / row["previous"]
        self.inspect(catalog, expected)
        raw = json.dumps(catalog, sort_keys=True).encode()
        pin = sha256(raw).hexdigest()
        self.index.mkdir(exist_ok=True)
        path = _plain(self.index) / (pin + ".json")
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(raw)
        _read(path, pin)
        return pin

    def load(self, pin):
        data = _json(self.index / (_key(pin) + ".json"), pin)
        require(data["entry"] == _sha(self.source), "维护入口已改变。")
        return data

    def inspect(self, catalog, expected=None):
        require(not (self.registry / "stable-pending.json").exists(), "另一次安装正在交接，请稍后再试。")
        selected = _json(self.registry / "stable.json")
        key = _key(selected["manifest"])
        require(selected["channel"] == "stable" and (expected is None or key == expected),
                "正式版本或通道已改变，请重新核对。")
        records = catalog["releases"]
        pair = []
        for current in (True, False):
            require(key in records, "此安装或前版不在已核验的本机记录中。")
            bound = records[key]
            require(re.fullmatch(r"[a-z0-9_-]+", bound["folder"]), "维护目录名称无效。")
            folder = self.work / bound["folder"]
            actual, meta, base, wid = _release(folder, key)
            require(actual == bound, "维护脚本或交接记录已变更。")
            _read(folder / "stable/app.zip", meta["app_sha256"])
            release = _installation(base, key, meta)
            if current:
                require(selected == release, "当前正式入口与安装槽不一致。")
                work = base / "workspace"
                recovery = _json(base / "recovery/active.json")
                require(_json(work / "workspace-id.json")["id"] == recovery["id"] == wid
                        and Path(recovery["home"]) == work and _plain(work / "workspace.sqlite3").is_file()
                        and _plain(Path(selected["cache"])).is_dir(), "工作区身份或恢复指针不符。")
                script = folder / "stable/stable.py"
                parent = actual["previous"]
                identity = wid
            else:
                require(folder.name == parent and wid == identity and all(
                    selected[k] == release[k] for k in ("workspace", "recovery", "cache", "profile", "gpu_uuid")),
                    "原版本不属于同一工作区或设备。")
            link = base.parent / ("entry-backup-" + key[:16]) / "new.lnk"
            require(_read(link) and (not current or _read(link) == _read(self.menu)),
                    "开始菜单与安装记录不一致。")
            pair.append(release)
            key = meta["predecessor"]
        self._service(selected, identity)
        return script, pair[0], pair[1]

    def _service(self, selected, identity):
        running = _json(self.registry / "running-stable.json")
        require(running == _json(Path(selected["root"]) / "server.json")
                and all(selected[k] == running[k] for k in ("version", "manifest", "channel", "slot", "root",
                                                           "workspace", "profile", "gpu_uuid")),
                "运行登记与当前安装不同，请从开始菜单打开 VIDEOENGINE。")
        service = _live(running["port"])
        require(service["managed"] is True and service["current"] is True and service["retired"] is False
                and service["workspace_id"] == identity and service["workspace"] == selected["workspace"]
                and all(service[part][k] == selected[k] for part in ("running", "required")
                        for k in ("version", "manifest", "channel")), "服务版本或工作区不一致。")
        require(service["busy"] is False, "工作台正在制作或写入，等待空闲后再操作。")
        require(_json(self.registry / "stable.json") == selected and _json(self.registry / "running-stable.json") == running
                and not (self.registry / "stable-pending.json").exists(), "检查期间登记已变化，请重新打开。")

    def dispatch(self, catalog, mode, ask=input):
        script, now, old = self.inspect(catalog)
        print("VIDEOENGINE  ·  本机正式通道")
        for label, item in (("当前版本", now), ("可回退至", old)):
            print(label, item["version"], "  安装槽", item["slot"])
            print("清单 SHA-256", item["manifest"])
        if mode == "check":
            return 0
        choice = "1" if mode == "verify" else ask("\n1  核对运行服务和项目    2  回退到上一版    回车退出\n请选择  ").strip()
        if choice not in ("1", "2"):
            return 0
        if choice == "2":
            print("请先保存网页草稿。回退只切换本机入口，不恢复历史项目数据。")
            if ask("确认回退到 " + old["version"] + " 请键入「回退」，其他输入取消  ").strip() != "回退":
                print("已取消，保留当前版本。")
                return 0
        # Check again after user input. Only the established updater changes
        # registration, under its own busy, package, lock and service guards.
        for action in (("verify",) if choice == "1" else ("verify", "rollback")):
            require(self.inspect(catalog, now["manifest"]) == (script, now, old), "确认期间版本有变化。")
            result = subprocess.run([sys.executable, "-IBX", "utf8", str(script), action, now["manifest"]],
                                    cwd=script.parent, stdin=subprocess.DEVNULL)
            if result.returncode:
                print("未完成本次核验，请按上述提示核对当前版本。")
                return result.returncode
        target = old if choice == "2" else now
        # The oldest verified pair can be restored even if its own predecessor
        # has no approved controller. Check the new pointer, not a third package.
        if choice == "2":
            require(_json(self.registry / "stable.json") == old, "回退后的正式登记不符。")
            self._service(old, _json(Path(old["workspace"]) / "workspace-id.json")["id"])
        else:
            self.inspect(catalog, target["manifest"])
        print("已核实当前版本", target["version"])
        return 0


def main():
    parser = argparse.ArgumentParser(description="按当前日用安装核对或回退 VIDEOENGINE")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--bind", metavar="MANIFEST")
    target.add_argument("--catalog", metavar="SHA256")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读核对安装、清单和服务")
    mode.add_argument("--verify", action="store_true", help="调用匹配版本的完整核对入口")
    args = parser.parse_args()
    interactive = not (args.bind or args.check or args.verify)
    try:
        require(sys.flags.isolated and sys.dont_write_bytecode, "请从本机版本维护快捷方式进入。")
        require(not interactive or (sys.stdin.isatty() and sys.stdout.isatty()), "请从本机版本维护快捷方式进入。")
        ui = Versions(Path(__file__).absolute(), _location(28) / "VIDEOENGINE/releases",
                      _location(2) / "VIDEOENGINE.lnk")
        if args.bind:
            require(not (args.check or args.verify), "绑定与检查分开执行。")
            print(ui.bind(args.bind))
            return 0
        return ui.dispatch(ui.load(args.catalog), "check" if args.check else "verify" if args.verify else "menu")
    except Blocked as error:
        print("已停止。", error)
    except (OSError, HTTPException, KeyError, TypeError, ValueError, IndexError, EOFError, KeyboardInterrupt):
        print("已停止。请确认安装盘和工作区可用，从开始菜单启动 VIDEOENGINE 后重新核对。")
    finally:
        if interactive and sys.stdin.isatty():
            try:
                input("\n按回车关闭。")
            except (EOFError, KeyboardInterrupt):
                pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
