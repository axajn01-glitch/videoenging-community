"""Select and run bounded, offline Windows regression checks. No install or inference."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Only reviewed non-generating tests may run. Never discover the whole test tree.
CHECKS = {
    "launcher": "installer/launcher/tests/test-compile.ps1 installer/launcher/tests/test-import.ps1 "
                "installer/launcher/tests/test-shell.ps1",
    "automation": "tests/test_maintenance.py",
    "gate": "tests/test_release_gate.py",
    "terms": "tests/test_terms.py tests/test_safety.py",
    "routing": "tests/test_workspace.py",
    "delta": "tests/test_media_delta.py",
    "delivery": "installer/tests/test_build_direct.py installer/tests/test_release_assets.py",
    "fetch": "installer/tests/test_origins.py installer/tests/test_wheel_source.py "
             "installer/tests/test_direct_runtime.py tests/step7_direct.ps1",
    "setup": "installer/tests/test-setup.ps1 installer/tests/test-setup-ui.ps1 "
             "installer/tests/test-recovery.ps1 tests/test-uninstall.ps1 tests/step7_preflight.ps1 tests/test_installer_native.py "
             "installer/tests/test-reuse.ps1 installer/tests/test-model-plan.ps1",
    "switch": "tests/test_local_versions.py installer/tests/test-activation.ps1 installer/tests/test-channels.ps1 "
              "installer/tests/test-launch-lock.ps1 installer/tests/test-launch-lock-timeout.ps1 "
              "installer/entry/test_entry_txn.py installer/entry/test_launch_timeout.py",
    "download": "tests/test_installer_download.py installer/tests/test-model-plan.ps1",
    "profile": "tests/test_step7b_profile.py tests/step7_preflight.ps1",
    "icon": "tests/test_favicon.py",
    "web": "tests/test_progress_poll.cjs tests/test_release_page.cjs tests/test_creative.cjs tests/test_draft_core.cjs tests/test_draft_board.cjs tests/test_film_branches.cjs tests/test_cut_ui.cjs tests/test_quick_settings.cjs tests/test_particle_home.cjs tests/test_cadence.cjs tests/test_film_review.cjs tests/test_scene_menu.cjs tests/test_shot_review.cjs tests/test_handoff.cjs tests/test_creator.cjs",
    "export": "tests/test_publishing.py tests/test_creator_center.py",
    "workspace": "tests/test_release_guard.py tests/test_media_job_resume.py tests/test_recovery.py",
    "memory": "tests/test_memory.py tests/test_assist_api.py tests/test_ve_params.py tests/test_creative_api.py tests/test_parameter_advice.py tests/test_draft_editor.py",
    "creation": "tests/test_h3_routing.py tests/test_first_frame_edit_guides.py tests/test_planner_prompt_roles.py tests/test_creation_controls.py tests/test_shot_intent.py tests/test_writer_model.py tests/test_beat_grid.py tests/test_visual_match.py tests/test_rolling_cut.py tests/test_cut_desk.py tests/test_cut_limits.py tests/test_handoff.py tests/test_slip_cut.py tests/test_action_events.py tests/test_cut_match.py tests/test_edit_clock.py tests/test_editing.py",
}
# These are review scopes, never automatic approval of hardware, licenses or user judgments.
IMPACT = {
    "launcher": "A1 permissions direct-sources user-flow distribution licenses",
    "automation": "", "gate": "distribution", "delta": "distribution", "delivery": "distribution licenses",
    "fetch": "A1 direct-sources", "setup": "A1 permissions", "switch": "A1 A5 workspace",
    "download": "A1 07-C", "profile": "A1 8GB 07-B",
    "icon": "", "web": "A2 A4 A5 A6 A7 user-flow", "export": "A2 A4 A6",
    "terms": "A1 A2 A4 A5 A6 A7 licenses user-flow", "routing": "A2 A4 A5 A6",
    "workspace": "A2 A4 A5 A6 A7", "memory": "A7",
    "creation": "A2 A3 A4 A6 output-quality",
}
RULES = [
    (r"^installer/launcher/(?:Launcher\.cs|Updates\.cs|app\.manifest|(?:Import|Host|Shell|setup)\.ps1|build\.py|verify\.py|tests/(?:UpdatesTests\.cs|test-package\.ps1))$",
     "launcher setup switch fetch profile download terms delivery gate"),
    (r"^installer/launcher/INSTALL\.md$", "launcher delivery"),
    (r"^(?:installer/uninstall-entry\.ps1|tools/uninstall/Uninstall-VIDEOENGINE\.(?:ps1|cmd))$", "setup switch delivery gate"),
    (r"^(?:tools/maintenance\.py|\.gitignore|\.gitattributes|\.github/workflows/[^/]+\.ya?ml)$", "automation gate"),
    (r"^tools/release_gate\.py$", "gate"),
    (r"^installer/tests/test-direct-media\.ps1$", "setup fetch"),
    (r"^installer/tests/test-incremental\.ps1$", "switch"),
    (r"^tools/media_delta\.py$", "delta"),
    (r"^installer/licenses/DIRECT\.txt$", "fetch delivery"),
    (r"^installer/licenses/MiniMax-H3(?:-Image)?\.txt$", "terms setup delivery gate web export"),
    (r"^videoengine/(?:terms|safety)\.py$", "terms routing web export gate"),
    (r"^installer/setup-ui\.ps1$", "terms setup switch fetch profile download delivery gate"),
    (r"^(?:LICENSE|installer/(?:licenses/.+|THIRD_PARTY\.md|BUILD\.md|INSTALL\.md|direct/.+\.md))$", "delivery"),
    (r"^(?:README\.md$|工作步骤\.md$|AGENTS\.md$|docs/.+\.md$)", ""),
    (r"^(?:tools/verify_delivery|installer/(?:build_direct|build_release|release_assets|verify_release))\.py$", "delivery delta gate"),
    (r"^installer/direct/(?:origins\.json|wheels\.lock\.json)$", "fetch setup delivery profile creation"),
    (r"^installer/direct/(?:bootstrap\.ps1|(?:origins|direct_runtime|wheel_source)\.py)$", "fetch setup delivery"),
    (r"^installer/(?:models\.json|build_runtime(?:_smoke)?\.py|build_runtime\.lock\.json|ffmpeg-upstream\.json|"
     r"ffmpeg_upstream\.py|environment\.ps1|selfcheck\.py)$", "download fetch setup profile creation delivery"),
    (r"^installer/(?:download\.py|download_ranges\.json|audit_install\.py)$", "download setup"),
    (r"^installer/(?:(?:preflight|setup(?:-core)?)\.ps1|SetupLauncher\.cs|native_probe\.py)$",
     "setup switch fetch profile download delivery"),
    (r"^(?:installer/(?:entry/(?:daily\.py|entry_txn\.py|step7\.json)|channels\.ps1|open\.ps1)|"
     r"videoengine/(?:release_context|local_versions)\.py)$", "switch workspace"),
    (r"^(?:installer/compat_probe|videoengine/compat07)\.py$", "profile setup creation"),
    (r"^web/favicon\.svg$", "icon"),
    (r"^web/(?:app\.js|index\.html|styles\.css)$", "web icon export memory terms"),
    (r"^videoengine/ve_(?:assist|params)\.py$", "memory web terms routing creation workspace"),
    (r"^web/(?:cut-desk|film-branches)\.(?:js|css)$", "web creation export"),
    (r"^web/(?:quick-settings|particle-home|cadence|film-review|scene-menu|shot-review|handoff|creator)\.(?:js|css)$", "web creation export terms memory workspace"),
    (r"^videoengine/(?:beat_grid|visual_match|rolling_cut|cut_desk|slip_cut|handoff|edit_clock|action_events|cut_match)\.py$", "web creation workspace export routing"),
    (r"^web/draft-(?:board|core|editor)\.(?:js|css)$", "web memory terms"),
    (r"^videoengine/draft_editor\.py$", "memory routing terms creation web workspace"),
    (r"^(?:videoengine/(?:shot_intent|writer_model)|tools/writer_eval)\.py$", "creation memory workspace"),
    (r"^videoengine/app\.py$", "web icon creation workspace memory export terms routing"),
    (r"^videoengine/publishing\.py$", "export"),
    (r"^videoengine/memory\.py$", "memory"),
    (r"^videoengine/(?:recovery_web|workspace_format_web)\.py$", "workspace memory switch icon"),
    # paths supplies model paths, recovery supplies shared file writers and
    # digests, and offline_loop runs the headless workers as well as recovery.
    (r"^videoengine/(?:paths|recovery|offline_loop)\.py$", "workspace memory switch creation export profile"),
    (r"^videoengine/(?:media|comfy_files|comfy_worker|h3|first_frame_editor|first_frame_ming|frames|editing|"
     r"retake|planner|storyboard_frames|edit_guides|cut_continuity|face_pose|gaze_pose|opening_review|"
     r"pose_reference|prop_match|reflection)\.py$", "creation workspace profile export"),
    (r"^(?:third_party/|benchmark/.+/(?:models|workflow|deployment).*\.json)", "creation profile delivery"),
]
A_ITEMS = {f"A{i}" for i in range(1, 8)}
PREFLIGHT = "installer/tests/test-direct-media.ps1"
TRANSITION = "installer/tests/test-incremental.ps1"
VERIFY = "tools/verify_delivery.py"


def select(paths):
    groups, unknown = set(), []
    for name in paths:
        tests = {g for g, items in CHECKS.items() if name in items.split()}
        if tests:
            groups.update(tests)
            continue
        for pattern, affected in RULES:
            if re.search(pattern, name):
                groups.update(affected.split())
                break
        else:
            unknown.append(name)
    if unknown:
        groups.update(CHECKS)  # still run only offline, approved checks
    return groups, sorted(unknown)


def affected(paths):
    """Distinguish requested additional checks from changes in product behavior."""
    groups, unknown = select(paths)
    if unknown:
        return set().union(*(v.split() for v in IMPACT.values())), ["L1", "L2", "L3", "L4", "L5"]
    product = [p for p in paths if not p.startswith(("tests/", "installer/tests/", "installer/entry/test_"))]
    behavior, _ = select(product)
    scope = set().union(*(IMPACT[g].split() for g in behavior))
    layers = ["L1"] if groups else []
    if behavior & {"creation", "export", "icon", "web", "workspace", "memory", "terms", "routing"}:
        layers.append("L2")
    if behavior & {"setup", "fetch", "download", "switch", "delta", "delivery"}:
        layers.append("L3")
    if any(re.match(r"^(?:installer/(?:models|direct/.+\.json|build_runtime|environment|selfcheck|native_probe|"
                    r"compat_probe|preflight)|videoengine/(?:compat07|media|comfy_worker|first_frame_|h3)|"
                    r"benchmark/|third_party/)", p) for p in product):
        layers.append("L4")
    if behavior & {"creation", "web", "terms"} or "installer/setup-ui.ps1" in product:
        layers.append("L5")
    return scope, layers


def selection(paths, has_package=False, has_previous=False, has_assets=False, has_component=False):
    groups, _ = select(paths)
    jobs = set()
    if has_component:
        groups.add("fetch")
    if has_package:
        groups.update(("setup", "fetch", "switch"))
        jobs.add(PREFLIGHT)
    if has_previous:
        jobs.add(TRANSITION)
    if has_assets:
        groups.update(("delivery", "delta", "terms", "web"))
        jobs.add(VERIFY)
    for group in groups:
        jobs.update(CHECKS[group].split())
    return groups, jobs


def expected_tests(paths, has_package=False, has_previous=False, has_assets=False, has_component=False):
    """Recompute the exact offline jobs from a diff and the evidence inputs."""
    return selection(paths, has_package, has_previous, has_assets, has_component)[1]


def git(*args, root=ROOT):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode("utf-8").strip("\n")


def changes(base, root=ROOT):
    if Path(git("rev-parse", "--show-toplevel", root=root)).resolve() != root.resolve():
        raise ValueError("Run from the source repository root")
    commit = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}", root=root)
    # A worktree reversal must not hide a committed or staged change.
    views = ((commit, "HEAD"), ("--cached", "HEAD"), ())
    diffs = [git("diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames",
                 "-z", *view, "--", root=root) for view in views]
    extra = git("ls-files", "--others", "--exclude-standard", "-z", root=root)
    return commit, sorted({p for view in [*diffs, extra] for p in view.split("\0") if p})


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def static_checks(paths, root=ROOT):
    """Parse changed sources only. Never import application code or invoke a setup script."""
    results = []
    for name in paths:
        path = root / name
        ext = path.suffix.lower()
        if ext not in {".py", ".json", ".js", ".cjs", ".ps1"} or not path.exists():
            continue
        row = {"path": name, "status": "passed"}
        try:
            if (not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root)
                    or path.stat().st_size > 32 * 1024**2):
                raise ValueError("Unsupported source or size")
            if ext == ".py":
                compile(path.read_bytes(), name, "exec", dont_inherit=True)
            elif ext == ".json":
                json.loads(path.read_bytes())
            else:
                env = os.environ.copy()
                if ext == ".ps1":
                    env.pop("PSMODULEPATH", None)
                    env["VE_SOURCE"] = str(path)
                    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                           "$ErrorActionPreference='Stop'; $tok=$null; $err=$null; "
                           "[void][System.Management.Automation.Language.Parser]::ParseFile("
                           "$env:VE_SOURCE,[ref]$tok,[ref]$err); if ($err) { $err; exit 1 }"]
                else:
                    env.pop("NODE_OPTIONS", None)
                    cmd = ["node", "--check", str(path)]
                result = subprocess.run(cmd, cwd=root, env=env, timeout=20,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                if result.returncode:
                    raise ValueError(result.stdout.decode("utf8", "replace")[-1000:])
        except (SyntaxError, ValueError, RecursionError, OSError, subprocess.TimeoutExpired) as error:
            row.update(status="failed", detail=str(error))
        results.append(row)
    return results


def medium(path, expected):
    if not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("Expected small Windows direct media")
    if not re.fullmatch("[0-9a-fA-F]{64}", expected) or digest(path) != expected.lower():
        raise ValueError("Media SHA-256 mismatch")
    with zipfile.ZipFile(path) as z:
        name = "VIDEOENGINE-Windows-x64/manifest.json"
        if z.namelist().count(name) != 1 or z.getinfo(name).file_size > 1024**2:
            raise ValueError("Invalid manifest")
        raw = z.read(name)
    manifest = json.loads(raw)
    keys = ("version", "delivery_revision", "source_commit", "channel")
    if (not isinstance(manifest, dict)
            or not all(isinstance(manifest.get(k), str) and manifest[k] for k in keys)
            or not re.fullmatch("[0-9a-f]{40}", manifest["source_commit"])):
        raise ValueError("Invalid media identity")
    return dict(sha256=expected.lower(), manifest_sha256=hashlib.sha256(raw).hexdigest(),
                **{k: manifest[k] for k in keys})


def source_state(paths):
    head = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    dirty = bool(git("status", "--porcelain", "--untracked-files=all"))
    result = dict(head=head, tree=tree, dirty=dirty)
    if dirty:
        hashes = {}
        for name in paths:
            file = ROOT / name
            if (file.is_symlink() or not file.resolve().is_relative_to(ROOT)
                    or (file.is_file() and file.stat().st_size > 32 * 1024**2)):
                raise ValueError("Unexpected symlink or large change, review before running")
            hashes[name] = digest(file) if file.is_file() else None
        result["working_sha256"] = hashes
    return result


def proof_matches(report, item):
    """Prevent receipts for one package accidentally being attached to another."""
    test = item["test"]
    if test not in (PREFLIGHT, TRANSITION, VERIFY):
        return True
    proof = item.get("proof", {})
    target = report["media"]
    if test == TRANSITION:
        for key, media in (("target", target), ("previous", report["previous"])):
            data = proof.get(key)
            if not isinstance(data, dict) or (
                data.get("source_commit"), data.get("package_sha256"), data.get("manifest_sha256"),
                data.get("revision"), data.get("version"), proof.get("channel")
            ) != (
                media["source_commit"], media["sha256"], media["manifest_sha256"],
                media["delivery_revision"], media["version"], media["channel"]
            ):
                return False
        return True
    return (proof.get("source_commit") == target["source_commit"]
            and proof.get("revision") == target["delivery_revision"]
            and proof.get("package_sha256" if test == PREFLIGHT else "zip_sha256") == target["sha256"]
            and proof.get("manifest" if test == PREFLIGHT else "manifest_sha256") == target["manifest_sha256"]
            and (test != VERIFY or proof.get("version") == target["version"]))


def recheck_assets(folder, proof):
    """Keep the original delivery proof valid through the last automated check."""
    hashes = proof.get("assets")
    if not isinstance(hashes, dict) or len(hashes) != 4:
        raise ValueError("Invalid delivery index")
    expected = {**hashes, "SHA256-DIRECT.txt": proof.get("index_sha256")}
    if {p.name for p in folder.iterdir()} != set(expected):
        raise ValueError("Delivery membership changed during verification")
    for name, checksum in expected.items():
        path = folder / name
        if (path.resolve(strict=True) != folder.resolve() / name or not path.is_file()
                or path.stat().st_size > 32 * 1024**2 or digest(path) != checksum):
            raise ValueError(f"Delivery changed during verification: {name}")


# Narrow these two legacy suites to tests that need neither fixture films nor sockets.
# Unlisted additions are reported as skipped until reviewed.
OFFLINE = {
    "test_recovery.py": {
        "test_invalid_point_does_not_hide_other_points_or_break_startup",
        "test_missing_database_does_not_recreate_at_runtime_or_on_start",
        "test_corrupt_or_replaced_database_is_preserved",
        "test_renamed_directory_needs_matching_id",
        "test_restore_consistency_and_bad_or_missing_blob",
        "test_missing_asset_names_exact_file_and_keeps_last_good_point",
        "test_migration_failure_restores_transaction_and_leaves_usable_snapshot",
    },
    "test_h3_routing.py": {
        "test_continuous_retake_samples_h3_video_with_its_original_audio_latent",
        "test_unobserved_source_trajectory_preserves_existing_h3_strategy",
        "test_pose_hold_only_for_waiting_without_a_subsequent_action",
        "test_legacy_retake_and_h3_retake_follow_the_source_backend",
        "test_timing_guides_feed_the_h3_sampler_without_replacing_the_selected_first_frame",
        "test_terminal_reference_is_a_distinct_adopted_image",
        "test_table_contact_wording_uses_measured_touchdown",
        "test_single_continuous_reaction_remains_one_shot",
        "test_scope_and_explicit_override",
    },
}


def unit(path):
    import unittest
    if not any(path in values.split() for values in CHECKS.values()):
        raise ValueError("Unregistered suite")
    def offline(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise PermissionError("Live network calls are outside the offline test suite")
    os.chdir(ROOT)
    sys.addaudithook(offline)
    sys.path.insert(0, str(ROOT))
    p = Path(path)
    if p.name in ("test_recovery.py", "test_workspace.py", "test_assist_api.py", "test_creative_api.py", "test_parameter_advice.py", "test_draft_editor.py", "test_cut_desk.py", "test_slip_cut.py", "test_handoff.py"):
        from videoengine import offline_loop
        offline_loop.install()
    suite = unittest.defaultTestLoader.discover(str(p.parent), pattern=p.name)
    if p.name in OFFLINE:
        def restrict(tests):
            for case in tests:
                if isinstance(case, unittest.TestSuite):
                    restrict(case)
                elif case._testMethodName.startswith("test_") and case._testMethodName not in OFFLINE[p.name]:
                    method = getattr(type(case), case._testMethodName)
                    skipped = unittest.skip("outside file-only, non-rendering suite")(method)
                    setattr(type(case), case._testMethodName, skipped)
        restrict(suite)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("VE_UNIT " + json.dumps(dict(total=result.testsRun, skipped=[
        f"{case.id()}: {reason}" for case, reason in result.skipped],
        expected_failures=[case.id() for case, _ in result.expectedFailures])))
    # unittest regards known failures as successful. Keep them visible for triage.
    return 0 if result.wasSuccessful() and result.testsRun and not result.expectedFailures else 1


def command(test, extra=()):
    if test == VERIFY:
        return [sys.executable, "-IBX", "utf8", test, *extra]
    if test.endswith(".py"):
        return [sys.executable, "-IBX", "utf8", str(Path(__file__).resolve()), "--unit", test]
    if test.endswith(".cjs"):
        return ["node", "--test-reporter=tap", test]
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", test, *extra]


# These PowerShell scripts predate JSON output. Require their actual final
# assertions, not merely a zero exit code and a line of text.
PS_MARKERS = {
    "installer/launcher/tests/test-compile.ps1": r"Launcher compilation passed",
    "installer/launcher/tests/test-import.ps1": r"Import checks passed: [1-9]\d*",
    "installer/launcher/tests/test-shell.ps1": r"Launcher shell checks passed: [1-9]\d*",
    "installer/tests/test-setup.ps1": r"Installer checks passed: [1-9]\d*",
    "installer/tests/test-setup-ui.ps1": r"WinForms inspect passed\.",
    "installer/tests/test-recovery.ps1": r"Recovery checks passed: [1-9]\d*",
    "tests/test-uninstall.ps1": (r"(?:SKIP actual hardlink [^\r\n]*\r?\n)?(?:SKIP actual junction [^\r\n]*\r?\n)?"
                                 r"PASS: [1-9]\d* install-removal assertions \([0-9.]+\)\."),
    "tests/step7_direct.ps1": r"Direct installer checks passed: [1-9]\d* \(isolated fixtures only\)",
    "installer/tests/test-model-plan.ps1": r"[1-9]\d* synthetic model budget checks passed",
    "installer/tests/test-reuse.ps1": r"Reuse checks passed: [1-9]\d*; link published: (?:True|False)",
    "installer/tests/test-activation.ps1": r"Entry activation checks passed: [1-9]\d*",
    "installer/tests/test-channels.ps1": r"Channel checks passed: [1-9]\d*",
    "installer/tests/test-launch-lock.ps1": r"PASS: stable-switch\.lock contention, then reuse\s+"
                                             r"PASS: launch\.lock contention, then reuse",
    "installer/tests/test-launch-lock-timeout.ps1": r"PASS timeout \(\d+ ms\), owner, retry after close, "
                                                     r"contents, non-sharing error",
}


def parse_result(test, output):
    """Validate the native result for each runner without trusting arbitrary log prose."""
    if test in PS_MARKERS:
        return ("passed" if re.fullmatch(PS_MARKERS[test], output.strip()) else "uncovered"), {}
    if test in {VERIFY, PREFLIGHT, TRANSITION, "tests/step7_preflight.ps1"}:
        proof = json.loads(output)
        if not isinstance(proof, dict):
            raise ValueError("Expected a structured test receipt")
        if test == VERIFY:
            valid = (proof.get("source_tree_verified") is True and proof.get("runtime_bundled") is False
                     and bool(proof.get("assets")) and bool(proof.get("index_sha256")))
        elif test == PREFLIGHT:
            valid = (proof.get("passed") is True and proof.get("mode") == "package"
                     and proof.get("gaps") == [] and bool(proof.get("checked")))
        elif test == TRANSITION:
            valid = (proof.get("passed") is True and type(proof.get("checks")) is int and proof["checks"] > 0
                     and bool(proof.get("previous")) and bool(proof.get("target")))
        else:
            valid = proof.get("passed") is True and bool(proof.get("cases"))
        return ("passed" if valid else "failed"), {"proof": proof}
    if test.endswith(".cjs"):
        fields = re.findall(r"(?m)^# (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$", output)
        stats = {k: int(v) for k, v in fields}
        if len(fields) != 6 or len(stats) != 6:
            return "uncovered", {}
        total = stats["tests"]
        if stats["fail"] or stats["cancelled"] or total > len(output) or total != sum(stats.values()) - total:
            return "failed", {}
        skipped = [f"node:test {k} {i+1}" for k in ("skipped", "todo") for i in range(stats[k])]
    else:
        rows = [line[8:] for line in output.splitlines() if line.startswith("VE_UNIT ")]
        if len(rows) != 1:
            return "uncovered", {}
        receipt = json.loads(rows[0])
        if not isinstance(receipt, dict) or set(receipt) != {"total", "skipped", "expected_failures"}:
            raise ValueError("Invalid unit test receipt")
        total, skipped = receipt["total"], receipt["skipped"]
        known = receipt["expected_failures"]
        if (type(total) is not int or total < 0 or not isinstance(skipped, list) or not isinstance(known, list)
                or len(skipped) + len(known) > total or not all(isinstance(s, str) and s.strip() for s in skipped + known)):
            raise ValueError("Invalid unit test counts")
        if known:
            return "failed", receipt
    status = "uncovered" if len(skipped) == total else "partial" if skipped else "passed"
    return status, dict(total=total, skipped=skipped)


def run(test, extra=(), component_archive=None):
    started = time.monotonic()
    print(f"running    {test}", flush=True)
    env = os.environ.copy()
    if test.endswith(".ps1"):
        # Let Windows PowerShell discover its own standard modules under a PS7 parent.
        env.pop("PSMODULEPATH", None)
    if test.endswith(".cjs"):
        env.pop("NODE_OPTIONS", None)
    env.pop("VIDEOENGING_ORIGIN_ARCHIVE", None)  # never scan the full runtime by default
    env.pop("VIDEOENGING_COMPONENT_ARCHIVE", None)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX"):
        env.pop(key, None)
    if component_archive and test == "installer/tests/test_origins.py":
        env["VIDEOENGING_COMPONENT_ARCHIVE"] = str(component_archive.resolve())
    try:
        result = subprocess.run(command(test, extra), cwd=ROOT, env=env, timeout=60,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout.decode("utf-8", "replace")
        try:
            status, counts = parse_result(test, output)
        except (ValueError, TypeError, RecursionError) as error:
            output += f"\nInvalid result: {error}"
            status, counts = "failed", {}
        counts["returncode"] = result.returncode
        if result.returncode:
            status = "failed"
    except (OSError, subprocess.TimeoutExpired) as error:
        output, status, counts = str(error), "failed", {}
    print(f"{status:10s} {test}", flush=True)
    if status in ("failed", "uncovered"):
        print(output[-1700:], flush=True)
    return dict(test=test, status=status, seconds=round(time.monotonic()-started, 2),
                detail=output[-4000:], **counts)


def checked_push(branch, head):
    if not branch or branch.startswith("-") or branch in {"main", "master", "HEAD"}:
        raise ValueError("Choose a development branch")
    git("check-ref-format", "refs/heads/" + branch)
    if (git("symbolic-ref", "--short", "HEAD") != branch or git("rev-parse", "HEAD") != head
            or git("status", "--porcelain", "--untracked-files=all")):
        raise ValueError("Push requires the same reviewed clean branch and commit")
    git("push", "--no-follow-tags", "origin", f"{head}:refs/heads/{branch}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--base", help="verified baseline commit, compare through current checkout")
    source.add_argument("--paths", nargs="+", help="explicit, partial check without Git comparison")
    parser.add_argument("--component-archive", type=Path, help="read only the small locked component sample")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--previous-package", type=Path)
    parser.add_argument("--previous-sha256")
    parser.add_argument("--push-branch", help="after checks, push this clean development branch to origin")
    parser.add_argument("--assets", type=Path, help="complete delivery folder for this clean HEAD")
    parser.add_argument("--report", type=Path, help="new local JSON path, never overwrite")
    args = parser.parse_args()
    if args.component_archive and not args.component_archive.is_file():
        parser.error("missing local component archive")
    if args.report and (args.report.exists() or args.report.suffix.lower() != ".json"):
        parser.error("choose a new .json report path")
    if (bool(args.package) != bool(args.sha256) or
            bool(args.previous_package) != bool(args.previous_sha256) or
            (args.previous_package and not args.package)):
        parser.error("provide the current ZIP and each ZIP's independently verified SHA-256")
    if args.base:
        base, paths = changes(args.base)
        source = source_state(paths)
    else:
        base, source = None, dict(head=None, tree=None, dirty=None)
        paths = sorted({p.replace("\\", "/").removeprefix("./") for p in args.paths})
    head, dirty = source["head"], source["dirty"]
    if args.push_branch and (not base or args.plan or dirty):
        parser.error("push needs a clean commit, verified --base and real test run")
    _, unknown = select(paths)
    scope, layers = affected(paths)
    groups, expected = selection(paths, bool(args.package), bool(args.previous_package),
                                 bool(args.assets), bool(args.component_archive))
    report = dict(schema=2, at=datetime.now(timezone.utc).isoformat(), base=base, **source,
                  layers=layers, source_stable=None, component_sample_requested=bool(args.component_archive),
                  scope="git" if base else "manual-subset", changed=paths, unmapped=unknown,
                  python=sys.version.split()[0], platform=sys.platform, checks=[])
    jobs = {}
    if args.assets:
        jobs[VERIFY] = ["--assets", str(args.assets.resolve()), "--source-commit", head]
    if args.package:
        report["media"] = medium(args.package, args.sha256)
        current = ["-Package", str(args.package.resolve()), "-Sha256", args.sha256]
        jobs[PREFLIGHT] = current
        if args.previous_package:
            report["previous"] = medium(args.previous_package, args.previous_sha256)
            jobs[TRANSITION] = current + [
                "-PreviousPackage", str(args.previous_package.resolve()), "-PreviousSha256", args.previous_sha256]
    if args.assets:
        if (not args.package or not head or dirty or args.package.resolve().parent != args.assets.resolve()
                or report["media"]["source_commit"] != head):
            parser.error("delivery requires a clean Git HEAD and its exact package in --assets")
    for test in sorted(expected - jobs.keys()):
        jobs[test] = []
    gaps = []
    if args.package and (dirty or report["media"]["source_commit"] != head):
        gaps.append("package does not represent a clean tested HEAD")
    if args.previous_package and report["previous"]["source_commit"] != base:
        if args.assets:
            parser.error("previous package must match the selected baseline commit")
        gaps.append("previous package differs from source baseline")
    if groups.intersection({"setup", "fetch", "profile", "switch"}) and not args.package:
        gaps.append("package-specific preflight")
    if "switch" in groups and not args.previous_package:
        gaps.append("two-package transition")
    if "delivery" in groups and not args.assets:
        gaps.append("release attachments")
    if not base:
        gaps.append("explicit subset only, no Git-based inheritance")
    report.update(groups=sorted(groups), tests=list(jobs), review=sorted(scope), not_run=gaps,
                  unchanged_candidates=sorted(A_ITEMS - scope) if base and not dirty and not unknown else [],
                  boundary="Offline automatic checks only. No GPU, real account, installation or human sign-off.")
    for key in ("groups", "layers", "review", "unmapped", "not_run", "unchanged_candidates"):
        print(f"{key}: {report[key]}")
    report["static_checks"] = static_checks(paths) if base and not args.plan and not unknown else []
    invalid = any(check["status"] != "passed" for check in report["static_checks"])
    if invalid:
        gaps.append("static check failed before test execution")
        for check in report["static_checks"]:
            if check["status"] != "passed":
                print(f"Failed to parse {check['path']}: {check['detail']}")
    if args.plan or invalid:
        report["unexecuted"] = list(jobs)
    else:
        for test, extra in jobs.items():
            item = run(test, extra, args.component_archive)
            if item.get("test") != test or (item["status"] == "passed" and not proof_matches(report, item)):
                item.update(status="failed", reason="Receipt does not match requested media")
            report["checks"].append(item)
            if test == VERIFY and item["status"] != "passed":
                gaps.append("delivery verification failed before loading package scripts")
                break
        report["unexecuted"] = list(jobs)[len(report["checks"]):]
        try:
            if base:
                report["source_stable"] = (changes(base) == (base, paths) and source_state(paths) == source)
                if not report["source_stable"]:
                    raise ValueError("Git checkout changed during verification")
            for key, path in (("media", args.package), ("previous", args.previous_package)):
                if path and medium(path, report[key]["sha256"]) != report[key]:
                    raise ValueError("Media changed during verification")
            if args.assets and report["checks"][0]["status"] == "passed":
                recheck_assets(args.assets, report["checks"][0]["proof"])
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
            invalid = True
            report["invalidated"] = str(error)
            print(f"Evidence invalidated: {error}")
    bad = [item for item in report["checks"] if item["status"] not in ("passed", "partial")]
    skipped = sum(len(item.get("skipped", [])) for item in report["checks"])
    failed = bool(bad or invalid or (report["unexecuted"] and not args.plan))
    if failed:
        report["unchanged_candidates"] = []
    status = ("failed" if failed else "review-unmapped" if unknown else "plan" if args.plan
              else "no-affected-checks" if not jobs else "partial" if skipped or gaps else "passed")
    report.update(status=status, skipped=skipped)
    print(f"{status}: {len(report['checks'])} test files, {len(bad)} failed/uncovered, {skipped} skipped")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
    if args.push_branch and not (failed or unknown):
        checked_push(args.push_branch, head)
        print(f"Pushed {head} to origin/{args.push_branch}")
    return 1 if failed else 2 if unknown else 0


if __name__ == "__main__":
    try:
        sys.exit(unit(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--unit" else main())
    except (ValueError, OSError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot verify inputs: {exc}")
