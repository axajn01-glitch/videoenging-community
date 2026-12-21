"""Audit an application-only Windows release and its paired text notices, offline.

Run with the outer application ZIP and the notices ZIP as the two arguments.
This validates packaging boundaries and checked texts, not a legal opinion.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import stat
import subprocess
import zipfile
from pathlib import Path

NOTICES = "videoenging-1.6.6-rc.23-notices.zip"
NOTICES_SHA = "9b576673274c5a060f52024dc195deed172eb5fbb94f1b2f940997c54722653d"
SETUP_SHA = "3f566baedd6251fe9289a2e356c97dd2da53e3937beff9b31b4aeeda10400aa0"
DIRECT6_SHA = "36723cdd5a7d8526bc78297e70040c6a206d2ae0ff7b7bbb78a04f0c22ae394e"
VERSION = "1.6.6-rc.23"
REVISION = "direct.11"
HISTORICAL = {}
# Release metadata, reviewed packaging tools and Windows setup/uninstall changes since ea9affc.
REVIEWED_EDITS = {
    "README.md",
    "docs/management/STATUS.md",
    "installer/BUILD.md",
    "installer/INSTALL.md",
    "installer/THIRD_PARTY.md",
    "installer/build_direct.py",
    "installer/build_release.py",
    "installer/licenses/DELIVERY/COMPONENTS.csv",
    "installer/licenses/DELIVERY/README.md",
    "installer/licenses/DELIVERY/SHA256.txt",
    "installer/setup-core.ps1",
    "installer/setup-ui.ps1",
    "installer/tests/test_build_direct.py",
    "tests/test-uninstall.ps1",
    "tools/maintenance.py",
    "tools/uninstall/Uninstall-VIDEOENGINE.ps1",
    "tools/verify_delivery.py",
    "工作步骤.md",
}
NEW_APPLICATION = {
    "installer/uninstall-entry.ps1",
    "videoengine/action_events.py",
    "videoengine/beat_grid.py",
    "videoengine/cut_desk.py",
    "videoengine/cut_match.py",
    "videoengine/draft_editor.py",
    "videoengine/edit_clock.py",
    "videoengine/handoff.py",
    "videoengine/local_versions.py",
    "videoengine/rolling_cut.py",
    "videoengine/shot_intent.py",
    "videoengine/slip_cut.py",
    "videoengine/ve_assist.py",
    "videoengine/ve_params.py",
    "videoengine/visual_match.py",
    "videoengine/writer_model.py",
    "web/cadence.css",
    "web/cadence.js",
    "web/creator.css",
    "web/creator.js",
    "web/cut-desk.css",
    "web/cut-desk.js",
    "web/draft-board.css",
    "web/draft-board.js",
    "web/draft-core.js",
    "web/draft-editor.css",
    "web/draft-editor.js",
    "web/film-branches.css",
    "web/film-branches.js",
    "web/film-review.css",
    "web/film-review.js",
    "web/handoff.css",
    "web/handoff.js",
    "web/particle-home.css",
    "web/particle-home.js",
    "web/quick-settings.css",
    "web/quick-settings.js",
    "web/scene-menu.css",
    "web/scene-menu.js",
    "web/shot-review.css",
    "web/shot-review.js",
}
NEW_SOURCE = {
    "installer/uninstall-entry.ps1",
    "tests/test_action_events.py",
    "tests/test_assist_api.py",
    "tests/test_beat_grid.py",
    "tests/test_cadence.cjs",
    "tests/test_creative.cjs",
    "tests/test_creative_api.py",
    "tests/test_creator.cjs",
    "tests/test_cut_desk.py",
    "tests/test_cut_limits.py",
    "tests/test_cut_match.py",
    "tests/test_cut_ui.cjs",
    "tests/test_draft_board.cjs",
    "tests/test_draft_core.cjs",
    "tests/test_draft_editor.py",
    "tests/test_edit_clock.py",
    "tests/test_film_branches.cjs",
    "tests/test_film_review.cjs",
    "tests/test_handoff.cjs",
    "tests/test_handoff.py",
    "tests/test_local_versions.py",
    "tests/test_parameter_advice.py",
    "tests/test_particle_home.cjs",
    "tests/test_quick_settings.cjs",
    "tests/test_rolling_cut.py",
    "tests/test_scene_menu.cjs",
    "tests/test_shot_intent.py",
    "tests/test_shot_review.cjs",
    "tests/test_slip_cut.py",
    "tests/test_ve_params.py",
    "tests/test_visual_match.py",
    "tests/test_writer_model.py",
    "tools/writer_eval.py",
    "videoengine/action_events.py",
    "videoengine/beat_grid.py",
    "videoengine/cut_desk.py",
    "videoengine/cut_match.py",
    "videoengine/draft_editor.py",
    "videoengine/edit_clock.py",
    "videoengine/handoff.py",
    "videoengine/local_versions.py",
    "videoengine/rolling_cut.py",
    "videoengine/shot_intent.py",
    "videoengine/slip_cut.py",
    "videoengine/ve_assist.py",
    "videoengine/ve_params.py",
    "videoengine/visual_match.py",
    "videoengine/writer_model.py",
    "web/cadence.css",
    "web/cadence.js",
    "web/creator.css",
    "web/creator.js",
    "web/cut-desk.css",
    "web/cut-desk.js",
    "web/draft-board.css",
    "web/draft-board.js",
    "web/draft-core.js",
    "web/draft-editor.css",
    "web/draft-editor.js",
    "web/film-branches.css",
    "web/film-branches.js",
    "web/film-review.css",
    "web/film-review.js",
    "web/handoff.css",
    "web/handoff.js",
    "web/particle-home.css",
    "web/particle-home.js",
    "web/quick-settings.css",
    "web/quick-settings.js",
    "web/scene-menu.css",
    "web/scene-menu.js",
    "web/shot-review.css",
    "web/shot-review.js",
}
# Both fingerprints cover the exact bytes of acquisition scripts and their tests.
APP_FINGERPRINT = "c35f92e06d688b6209904bbd5895f09bd1dcb1330d7fdd0bbd60cb35f332f431"
SOURCE_FINGERPRINT = "d4da40d2b13e76b12aa5d93577c977749a618faaf4b95e543ee33170708e2e6c"
OUTER_NAMES_SHA = "6fc0674eefdd6289ac1ece41f948f0e7873c6103001d019e2ce01f3ea886834f"
PLAN_SHA = "31bea16ad3e38462f45a854242d8915187ab44da11393a9a15fce94e21ab458d"
MAX_ARCHIVE = 32 * 1024**2  # small direct media only, not the full runtime
DIRECT_FILES = {"installer/direct/" + name for name in (
    "bootstrap.ps1", "origins.py", "origins.json", "ORIGINS.md", "wheel_source.py",
    "wheels.lock.json", "WHEELS.md", "direct_runtime.py"
)} | {"installer/licenses/DIRECT.txt"}
PREFIX = "installer/licenses/DELIVERY/"
PINS = {
    "installer/direct/origins.json": "6efb796db391f95e7e3d63a643fb14b272ee6a7377f5da69a1510313e8721ea9",
    "installer/direct/wheels.lock.json": "8dc2d71dddc31964f021b9d77aa11cd156058792a7a9f3a1c01abc759e566069",
    "installer/runtime-inventory.json": "473aff5e8150c6337112cfb59ac6a31132cd06baa2eebe84d3818afb47c4d20e",
    "web/favicon.svg": "716489e8b44a6f72874a5efca1a6bb6ca224587d82520303385bacee22dc8f50",
    "installer/SetupLauncher.cs": "d8a0e8bf38321e222b9c4e61aab9a22fc63faf24797c44287a1ccc1ce1083f0e",
    "installer/models.json": "5beeeff365c9555d477d4b7ee6c03871c8bca0cffdb95dd1da2afcf9bf3e6cf2",
    "installer/build_runtime.lock.json": "378b94dbf8aaf190190b7d1e1f4cff4fed2dae9f0059bffe1c322600e3b6ef60",
    "third_party/facepose/SOURCE.md": "922e922d7cc7b1060457f88fe19ee712d4a1c7e992763b4885fdd830c75a1d9a",
    "third_party/facepose/mediapipe_face_fp32.safetensors": "a98c4806081d40eba35102a0f6dc0000c2e1388b72cf24e691703d0605bd888a",
    "third_party/pico/SOURCE.md": "ec8322ff45cfc3dbfba272acc4b13ab4885c5656b14989501e8325194853fad8",
    "third_party/pico/facefinder": "d8014993e7298c7b1865d1f8b855d6dbf4ec5c808bf879e2091ab6837abf90cd",
    "third_party/vimax/SOURCE.md": "e884bbff5749856cbcf459342a92e57e11fb638d68d3da9a593389b7ebec0e5b",
    "third_party/vimax/prompts.json": "36788da893b7bbc5aef3e0f4f313112430190c4c0fa1ca25b4e5d9cdbff2012c",
    "benchmark/h3-first-frame/workflow.json": "8899052f9c7942c09416711e2baa603f663a7720bf624b6b17bad4506757e38e",
    "benchmark/step2/workflow-cat.json": "e733b74d64dc283017492debf3248d33692b90b99382ab4dcf737e877090330e",
    "benchmark/step2/workflow-guided.json": "f829b13b46de08adcbbcfb4af2d5573e760a60cea51e6407ffd41343d9a3d2af",
}
TEXT = {".py", ".ps1", ".md", ".txt", ".cs", ".cmd", ".json", ".csv", ".js", ".html", ".css", ".psm1"}
LOCAL = re.compile(rb"(?i)(?:[a-z]:[\\/]+users[\\/]+[^\\/]+\x5c|/[U]sers/[^/]+/|gh[pousr]_[a-z0-9]{16}|github_pat_[a-z0-9_]{20}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----)")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check(condition, item):
    if not condition:
        raise ValueError(f"Release content check failed: {item}")


def read_small(path, maximum=MAX_ARCHIVE):
    check(path.is_file() and 0 < path.stat().st_size <= maximum, "invalid size " + path.name)
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    check(len(raw) <= maximum, "oversize " + path.name)
    return raw


def fingerprint(files):
    """Bind paths, and the bytes of every file whose edit has not been reviewed."""
    entries = {k: None if k in REVIEWED_EDITS else sha(v) for k, v in files.items()}
    return sha(json.dumps(entries, sort_keys=True, ensure_ascii=False).encode())


def review_source(files):
    check(NEW_SOURCE <= files.keys(), "missing reviewed source additions")
    baseline = {k: v for k, v in files.items() if k not in NEW_SOURCE}
    check(fingerprint(baseline) == SOURCE_FINGERPRINT, "unreviewed source addition, removal or change")
    for name in NEW_SOURCE | REVIEWED_EDITS:
        check_text(name, files[name], source=True)


def review_application(files):
    check(NEW_APPLICATION <= files.keys(), "missing local terms or safety module")
    baseline = {k: v for k, v in files.items() if k not in NEW_APPLICATION}
    check(fingerprint(baseline) == APP_FINGERPRINT, "unreviewed application contents")
    for name in NEW_APPLICATION:
        check_text(name, files[name])
        check(files[name].strip(), "empty module " + name)


def read_zip(data, *, source=False, direct=False):
    files = {}
    seen = set()
    check(len(data) <= MAX_ARCHIVE, "archive size")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        check(len(z.infolist()) <= 1024 and sum(i.file_size for i in z.infolist()) <= MAX_ARCHIVE,
              "expanded ZIP budget")
        check(not z.comment or source, "unexpected ZIP comment")
        offset = 0
        directory_size = 0
        for i in z.infolist():
            name = i.filename
            check(i.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) and
                  not i.comment and not (i.flag_bits & 1), "unsupported member " + name)
            check(not i.is_dir() or (source and not i.file_size), "unexpected directory " + name)
            if direct:
                # Our direct builder writes plain files with fixed ZIP headers.
                # Check for hidden headers, trailing data, extra fields and prepended payloads.
                check(not i.extra and not i.is_dir() and i.external_attr >> 16 == 0o100644
                      and i.header_offset == offset, "unexpected ZIP layout " + name)
                header = i.FileHeader()
                check(data[offset:offset+len(header)] == header, "unexpected local header " + name)
                offset += len(header) + i.compress_size
                directory_size += 46 + len(name.encode("utf8"))
            check(i.orig_filename == name and ":" not in name and "\\" not in name, name)
            parts = name.removesuffix("/").split("/")
            if source:
                check(parts[0] == "videoenging", name)
                if len(parts) > 1 and parts[1] in {".gitattributes", ".gitignore", ".github"}:
                    parts[1] = parts[1][1:]
            check(all(p and p == p.strip(" .") for p in parts), name)
            check(name.casefold() not in seen and not stat.S_ISLNK(i.external_attr >> 16), name)
            seen.add(name.casefold())
            if not i.is_dir():
                files[name] = z.read(i)
        if direct:
            check(offset == z.start_dir and offset + directory_size + 22 + len(z.comment) == len(data),
                  "unexpected ZIP length")
    return files


def attest(notices):
    check(sha(notices) == NOTICES_SHA, NOTICES)
    evidence = read_zip(notices)
    rows = [line.split("  ", 1) for line in evidence["SHA256.txt"].decode().splitlines()]
    check(len(rows) == len(evidence) - 1, "notices index length")
    check({k for _, k in rows} == set(evidence) - {"SHA256.txt"}, "notices membership")
    for h, k in rows:
        check(sha(evidence[k]) == h, k)
    pins = dict(PINS)
    originals = set()
    index = list(csv.reader(io.StringIO(evidence["NOTICES.csv"].decode("utf-8-sig"))))[1:]
    for origin, location, size, h, path in index:
        data = evidence[path]
        check(str(len(data)) == size and sha(data) == h, location)
        originals.add(path)
        if origin == "app.zip":
            pins[location] = h
    check(originals == {k for k in evidence if k.startswith("texts/")}, "notice reference")
    for name in ("README.md", "COMPONENTS.csv"):
        pins[PREFIX + name] = sha(evidence[name])
    lines = "".join(f"{pins[PREFIX + k]}  {k}\n" for k in ("COMPONENTS.csv", "README.md"))
    pins[PREFIX + "SHA256.txt"] = sha((lines + NOTICES_SHA + "  " + NOTICES + "\n").encode())
    return pins, len(index), len(originals)


def check_text(path, body, *, source=False):
    check(Path(path).suffix in TEXT or (source and path.endswith(".cjs")) or Path(path).name in ("LICENSE", "NOTICE") or
          (path == "web/favicon.svg" and sha(body) == PINS[path]), path)
    body.decode("utf-8-sig")
    check(b"\0" not in body and not LOCAL.search(body), path)


def verify_plan(plan, app, files):
    spec = json.loads(plan)
    lock = json.loads(app["installer/build_runtime.lock.json"])
    check(spec["format"] == "direct-v1" and spec["baseline"] == lock["groups"]
          == json.loads(app["installer/runtime-inventory.json"])["groups"], "runtime inventory")
    check(spec["wheel_groups"] == json.loads(app["installer/direct/wheels.lock.json"])["groups"],
          "wheel groups")
    check(spec["files"].keys() == DIRECT_FILES, "runtime plan membership")
    for name, digest in spec["files"].items():
        check(name in files and name in app and files[name] == app[name] and sha(app[name]) == digest,
              "runtime plan file " + name)


def check_plan_baseline(plan):
    # Progress reporting changes helper digests only. The component inventory remains locked.
    check(sha(plan) == PLAN_SHA, "unreviewed runtime acquisition plan")


def check_disclosures(app):
    """Confirm delivery of required strings. Visibility and consent need a UI check."""
    locations = {
        "installer/setup-ui.ps1": ("W006", "W007", "territory", "联网", "hf-mirror.com", "modelscope.cn"),
        "web/index.html": ('class="model-license"', "举报"),
    }
    for name, specific in locations.items():
        text = app[name].decode("utf-8-sig")
        for phrase in ("MiniMax H3", "MiniMax-H3-Image", "第 V 节", "附件 A",
                       "欧盟、英国、韩国和美国", "输出", *specific):
            check(phrase in text, "missing model disclosure in " + name + " " + phrase)
    for name in ("web/app.js", "videoengine/terms.py"):
        check(b"X-Videoengine-Disclosure" in app[name], "missing publication confirmation in " + name)
    check(b"terms.require_disclosure(" in app["videoengine/app.py"], "missing publication guard")
    for phrase in (b"territory", b"component_rights"):
        check(phrase in app["installer/setup-core.ps1"], "missing worker consent guard")


def guide(proof):
    commit = proof["source_commit"]
    return f"""# videoenging {VERSION} · Windows x64 · {REVISION}

direct.11 使用岩灰·冰蓝安装窗口。完整解压后双击 Setup.exe，选择安装位置，核对地区与使用权、阅读并确认协议，点击「立即安装」。需要微软系统组件时，先授权并完成微软窗口中的确认。自检通过后点击「启动软件」。

**之前装到一半**　保留旧目录，用新版在原位置继续。安装器核对 direct.7–10 的原件和可验证断点，不用运行修复脚本。临时断网后自动重试，服务器返回正确范围（Range）才接续。进度按阶段和文件分别显示。遇到文件异常可用「检查与修复」。
保留 direct.8 对 Lib/EXTERNALLY-MANAGED 的修复。

新电脑请准备 Windows x64、支持的 NVIDIA 独显、系统 tar.exe 和微软签名的 VC++ v14 x64 14.44.35211.0 或以上版本。安装完成后，从「VIDEOENGINE 测试版」进入，播放「安装自检」。

卸载前先保存工作并退出工作台。从 Windows「设置 → 应用 → 已安装的应用」选择「videoenging 测试版」卸载，或在开始菜单打开「卸载 videoenging 测试版」。默认保留项目、成片、模型和运行组件。若系统没有列出该应用，请用安装包内的 tools/uninstall/Uninstall-VIDEOENGINE.cmd。

1. 安装只需 Windows ZIP。可选核验请另取同一候选包的 SHA256-DIRECT.txt，使用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 比较同名文件摘要，不一致时停止。
2. 阅读安装窗口中的第三方说明和两份 MiniMax 许可，尤其是第 V 节和附件 A。先确认适用地区、用途、联网来源和授权。
3. 完整解压 videoenging-{VERSION}-{REVISION}-windows-x64.zip 至可写的短路径，进入 VIDEOENGINE-Windows-x64，双击 Setup.exe。请勿单独移动 EXE。预览安装不接管正式入口。
4. 首次安装建议预留至少 100 GiB 及额外创作空间。核对可复用文件后，经同意联网取得缺项并自检。准备完成后可离线创作。未在全新电脑上复验本版首次联网安装至成片的完整流程。
5. 每位创作者先核对所在地、用途和第三方权利，再自行确认协议。欧盟、英国、韩国和美国不在社区许可范围内，模型及其输出的使用和展示均受限制。无法确认时停止使用。
6. 公开分享须显著声明 AI 生成，核对可展示地区与素材授权。发现问题可通过[项目 Issues](https://github.com/axajn01-glitch/videoenging-community/issues/new)举报，勿附隐私信息。不会自动发布或发送举报。

MIT 仅覆盖自有代码。许可附件为 {NOTICES}。介质不含完整运行包、FFmpeg 套件或 13 项生成权重。
确认 W006、W007 相应来源与授权后才可取得，无法确认时停止。不要混入旧分卷、安装槽或个人项目。实际验收范围与未覆盖的环境见源码包中的 docs/management/STATUS.md。

源码提交 `{commit}`
 · manifest.json SHA-256 `{proof['manifest_sha256']}`
""".encode("utf8")


def verify(outer, notices):
    pins, refs, texts = attest(notices)
    contents = read_zip(outer, direct=True)
    root = "VIDEOENGINE-Windows-x64/"
    check(all(k.startswith(root) for k in contents), "single setup directory")
    files = {k[len(root):]: v for k, v in contents.items()}
    check(sha(json.dumps(sorted(files), ensure_ascii=False).encode()) == OUTER_NAMES_SHA,
          "unreviewed or missing Windows ZIP member")
    check(sha(files["Setup.exe"]) == SETUP_SHA, "launcher")
    for name, body in files.items():
        if name not in {"Setup.exe", "app.zip"}:
            check_text(name, body)
    manifest = json.loads(files["manifest.json"].decode("utf-8-sig"))
    check(re.fullmatch("[0-9a-f]{40}", manifest["source_commit"]), "commit")
    revision = manifest.get("delivery_revision")
    check(manifest.get("channel") == "preview" and manifest.get("version") == VERSION
          and (revision == REVISION or (revision in HISTORICAL and sha(outer) == HISTORICAL[revision][0])),
          "candidate identity")
    check(manifest.get("schema") == 1 and set(manifest) == {
        "channel", "delivery_revision", "notices_sha256", "packages", "schema", "source_commit", "version"
    } and files["manifest.json"] == (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode(),
          "manifest schema")
    check(manifest.get("notices_sha256") == NOTICES_SHA, "manifest notices")
    runtime = [p for p in manifest["packages"] if p["role"] == "runtime"]
    plan = files["runtime-plan.json"]
    check(all(set(p) == {"role", "file", "format", "sha256", "bytes", "expanded_bytes"}
              for p in manifest["packages"]), "package schema")
    check(len(manifest["packages"]) == 2 and len(runtime) == 1 and runtime[0]["file"] == "runtime-plan.json"
          and runtime[0]["format"] == "direct-v1" and runtime[0]["sha256"] == sha(plan)
          and runtime[0]["bytes"] == len(plan), "runtime plan")
    entries = [p for p in manifest["packages"] if p["role"] == "app"]
    check(len(entries) == 1 and entries[0]["file"] == "app.zip" and entries[0]["format"] == "zip",
          "app manifest")
    check(entries[0]["sha256"] == sha(files["app.zip"]) and entries[0]["bytes"] == len(files["app.zip"]), "app.zip")
    app = read_zip(files["app.zip"], direct=True)
    if revision == REVISION:
        review_application(app)
        for path in ("installer/setup.ps1", "installer/setup-core.ps1", "installer/setup-ui.ps1", "installer/uninstall-entry.ps1",
                     "tools/uninstall/Uninstall-VIDEOENGINE.cmd", "tools/uninstall/Uninstall-VIDEOENGINE.ps1"):
            check(path in files and files[path] == app[path], "uninstaller or setup mismatch " + path)
        check_plan_baseline(plan)
        check_disclosures(app)
    check(runtime[0]["expanded_bytes"] == json.loads(app["installer/build_runtime.lock.json"])["archive"]["expanded_bytes"],
          "runtime allocation")
    verify_plan(plan, app, files)
    check(set(files) - {"Setup.exe", "manifest.json", "app.zip", "runtime-plan.json"} <= set(app),
          "unexpected outer files")
    check(entries[0]["expanded_bytes"] == sum(map(len, app.values())), "expanded size")
    check("videoengine/publishing.py" in app and "web/favicon.svg" in app, "publishing and icon")
    for path, expected in pins.items():
        check(path in app and sha(app[path]) == expected, path)
        if path.startswith("installer/licenses/") or path == "LICENSE":
            check(path in files and files[path] == app[path], "outer " + path)
    for path, body in app.items():
        if path.startswith("third_party/"):
            check(path in pins, path)
        else:
            check_text(path, body)
        if path in files:
            check(files[path] == body, "divergent copy " + path)
    return {"version": manifest["version"], "source_commit": manifest["source_commit"],
            "revision": revision, "manifest_sha256": sha(files["manifest.json"]),
            "application_files": len(app), "outer_files": len(files), "notices": refs,
            "unique_texts": texts, "checked_pins": len(pins), "runtime_bundled": False,
            "setup_sha256": SETUP_SHA, "notices_sha256": NOTICES_SHA, "zip_sha256": sha(outer)}


def check_source_tree(commit, tree):
    """Check the complete exported source against the selected Git objects, not local working files."""
    git = ["git", "-C", str(Path(__file__).resolve().parents[1])]
    check(subprocess.check_output(git + ["rev-parse", "HEAD"]).decode().strip() == commit,
          "selected checkout HEAD")
    listed = set()
    for entry in subprocess.check_output(git + ["ls-tree", "-r", "-z", commit]).split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        key = "videoenging/" + path.decode()
        listed.add(key)
        check(key in tree, "missing source " + key)
        body = tree[key]
        oid = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
        mode = "100644"
        check(metadata.decode().split() == [mode, "blob", oid], "source object " + key)
    check(tree.keys() == listed, "extra source files")


def verify_assets(folder, *, source_commit=None):
    """Read back the complete five-file delivery. Independently compare the trusted index on receipt."""
    index_path = folder / "SHA256-DIRECT.txt"
    check(index_path.resolve(strict=True) == folder.resolve() / index_path.name, "index location")
    raw_index = read_small(index_path, 4096)
    lines = raw_index.decode("utf8").splitlines()
    index = dict(line.split("  ", 1)[::-1] for line in lines)
    allowed = {f"videoenging-{VERSION}-{r}-windows-x64.zip" for r in (*HISTORICAL, REVISION)}
    names = set(index) & allowed
    check(len(names) == 1, "expected one Windows ZIP")
    windows = names.pop()
    source = windows.removesuffix("windows-x64.zip") + "source.zip"
    check(len(lines) == 4 and set(index) == {windows, source, NOTICES, "DIRECT-INSTALL.md"},
          "release index membership")
    check({p.name for p in folder.iterdir()} == set(index) | {"SHA256-DIRECT.txt"}, "release folder")
    data = {}
    for name, digest in index.items():
        path = folder / name
        check(path.resolve(strict=True) == folder.resolve() / name and path.is_file(), name)
        data[name] = read_small(path)
        check(sha(data[name]) == digest, name)
    proof = verify(data[windows], data[NOTICES])
    check(windows == f"videoenging-{VERSION}-{proof['revision']}-windows-x64.zip", "release name")
    with zipfile.ZipFile(io.BytesIO(data[source])) as z:
        check(z.comment == proof["source_commit"].encode(), "source commit")
    current = proof["revision"] == REVISION
    tree = read_zip(data[source], source=True, direct=current)
    if current:
        check(data["DIRECT-INSTALL.md"] == guide(proof), "installation guide content")
        review_source({key.removeprefix("videoenging/"): value for key, value in tree.items()})
    else:
        check(sha(raw_index) == HISTORICAL[proof["revision"]][1], "historical release index")
    if source_commit is not None:
        check(source_commit == proof["source_commit"], "selected source commit")
        check_source_tree(source_commit, tree)
    payload = read_zip(read_zip(data[windows])["VIDEOENGINE-Windows-x64/app.zip"])
    for name, body in payload.items():
        if name != "installer/runtime-inventory.json":
            check(tree.get("videoenging/" + name) == body, "source mismatch " + name)
    check(proof["source_commit"].encode() in data["DIRECT-INSTALL.md"], "guide commit")
    return dict(proof, source_files=len(tree), source_tree_verified=source_commit is not None, assets=index,
                index_sha256=sha(raw_index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application_zip", type=Path, nargs="?")
    parser.add_argument("notices_zip", type=Path, nargs="?")
    parser.add_argument("--assets", type=Path, help="Directory containing exactly the five release assets")
    parser.add_argument("--source-commit", help="Also match every source archive member against this checkout's HEAD")
    args = parser.parse_args()
    if args.assets and not args.application_zip:
        result = verify_assets(args.assets, source_commit=args.source_commit)
    elif args.application_zip and args.notices_zip and not args.assets and not args.source_commit:
        result = verify(read_small(args.application_zip), read_small(args.notices_zip))
    else:
        parser.error("Provide either the Windows and notices ZIPs or --assets DIRECTORY")
    print(json.dumps(result, indent=2))
