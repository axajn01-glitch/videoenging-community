"""Offline release checks. Never publishes, tags, installs or changes a live workspace."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import maintenance as ci
import media_delta as delta
import verify_delivery as delivery

STATUS = "docs/management/STATUS.md"
CASES = ("development", "candidate", "update", "preview", "stable")
EXTERNAL = ("H3-V2", "H3-V4", "H3-V5")
SHA = re.compile("[0-9a-f]{64}")
OPTIONAL = {
    "test_origins.Origins.test_enrolled_archive: Optional qualified runtime",
    "test_origins.Origins.test_locked_clipproj_local_projection: Optional local runtime.zip for the 22-member ClipProj projection",
    "test_publishing.PublishTests.test_actual_media_and_version: local footage needed",
    "test_creator_center.CreatorCenterTests.test_existing_film_downloads_and_browser_failure_preserve_files: local STEP 06 footage unavailable",
}
for case in (
    "test_h3_routing.LocalModelSelection.test_h3_conversion_keeps_native_trim_handles",
    "test_h3_routing.LocalModelSelection.test_sound_cues_follow_the_visible_action_in_measured_h3_clips",
    "test_recovery.WorkspaceRecovery.test_browser_locates_moved_directory_and_refuses_unrelated_database",
    "test_recovery.WorkspaceRecovery.test_corrupted_db_restore_in_ui_preserves_original",
    "test_recovery.WorkspaceRecovery.test_explicit_new_workspace_keeps_old_files_and_points",
    "test_recovery.WorkspaceRecovery.test_legacy_upgrade_point_precedes_identity_change",
    "test_recovery.WorkspaceRecovery.test_new_version_after_restore_creates_backup_and_preserves_old_data",
    "test_recovery.WorkspaceRecovery.test_newer_format_rejects_writes_and_offers_readonly_view",
):
    OPTIONAL.add(case + ": outside file-only, non-rendering suite")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def load(path):
    def once(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON key")
        return result
    require(path.is_file() and path.stat().st_size <= 4 * 1024**2, "Expected a small JSON receipt")
    data = json.loads(path.read_bytes().decode("utf-8-sig"), object_pairs_hook=once)
    require(isinstance(data, dict), "Expected an object")
    return data


def acceptances(markdown):
    """Use the existing acceptance table, never a later historical occurrence."""
    section = markdown.partition('<a id="rc"></a>')[2].split('<a id=', 1)[0]
    found, seen = {}, set()
    for key, verdict, evidence in re.findall(
            r"^\|\s*(A[1-7]) [^|\n]+\|([^|\n]+)\|([^|\n]+)\|\s*$", section, re.M):
        require(key not in seen, f"Ambiguous acceptance row {key}")
        seen.add(key)
        verdict = verdict.strip()
        if (re.match(r"^(?:原 07 )?(?:通过|继承通过|已完成并通过)", verdict)
                and not re.search("未通过|失败|待核|待验证|撤回|待解决", verdict) and evidence.strip()):
            found[key] = verdict
    return found


def status_rows(markdown):
    """An absent or incomplete external review can never grant clearance."""
    rows = {}
    for item in (*EXTERNAL, "STABLE", "DEFECT"):
        matches = re.findall(r"^\| " + item + r" \| ([^|\n]+) \| ([^|\n]+) \|$", markdown, re.M)
        if len(matches) == 1 and matches[0][1].strip():
            rows[item] = matches[0][0].strip()
    return rows


# These are small, offline, mandatory tests of the distributed controls.
# No inherited approval or optional footage exception can replace an incomplete run.
LOCAL_CONTROLS = frozenset({
    "tests/test_terms.py", "tests/test_safety.py",
    "tests/test_release_page.cjs", "tests/test_progress_poll.cjs",
    "tests/step7_direct.ps1",
})


def control_evidence(report):
    results = {c["test"]: c["status"] for c in report["checks"] if c["test"] in LOCAL_CONTROLS}
    require(set(results) == LOCAL_CONTROLS and all(state == "passed" for state in results.values()),
            "Missing or incomplete local protection tests")
    return sorted(results)


def validate_jobs(report, expected):
    tests, checks = report["tests"], report["checks"]
    require(len(tests) == len(set(tests)) and set(tests) == expected, "Test selection differs from source")
    require(tests == [item["test"] for item in checks] and report["unexecuted"] == [],
            "Missing, duplicate or reordered checks")
    skips = []
    proofs = {}
    for item in checks:
        name, state = item["test"], item["status"]
        require(state in ("passed", "partial"), f"Failed or uncovered: {name}")
        require(type(item.get("returncode")) is int and item["returncode"] == 0,
                f"Missing or abnormal exit code: {name}")
        require(not item.get("expected_failures"), f"Unresolved expected failures: {name}")
        if name in ci.PS_MARKERS or name == "tests/step7_preflight.ps1":
            state2, parsed = ci.parse_result(name, item.get("detail", ""))
            require(state2 == state and parsed.get("proof") == item.get("proof"), f"Invalid assertions: {name}")
        missing = item.get("skipped", [])
        require(isinstance(missing, list) and all(isinstance(s, str) and s for s in missing)
                and (state == "partial") == bool(missing), f"Bad skip status: {name}")
        if name.endswith((".py", ".cjs")) and name != ci.VERIFY:
            require(type(item.get("total")) is int and item["total"] > len(missing),
                    f"No executed cases: {name}")
        skips.extend(missing)
        if name in (ci.PREFLIGHT, ci.TRANSITION, ci.VERIFY):
            require(state == "passed" and ci.proof_matches(report, item), f"Mismatched receipt: {name}")
            proofs[name] = item["proof"]
    require(len(skips) == report["skipped"], "Skip total differs")
    expected_status = ("no-affected-checks" if not tests else
                       "partial" if skips or report["not_run"] else "passed")
    require(report["status"] == expected_status, "Invalid result summary")
    return proofs, skips


def inspect_ci(report, base, packaged):
    commit, paths = ci.changes(base)
    head = ci.git("rev-parse", "HEAD")
    tree = ci.git("rev-parse", "HEAD^{tree}")
    require(not ci.git("status", "--porcelain", "--untracked-files=all"), "Dirty checkout")
    require(report["schema"] == 2 and report["scope"] == "git" and report["dirty"] is False
            and report["source_stable"] is True and not report.get("invalidated"), "Unbound test run")
    require((commit, paths, head, tree) == (report["base"], report["changed"], report["head"], report["tree"]),
            "Wrong baseline, diff or target")
    scope, layers = ci.affected(paths)
    require(not ci.select(paths)[1] and report["unmapped"] == [] and report["review"] == sorted(scope)
            and report["layers"] == layers, "Unmapped or inconsistent impact")
    require(type(report["component_sample_requested"]) is bool, "Missing sample choice")
    expected = ci.expected_tests(paths, "media" in report, "previous" in report,
                                 packaged, report["component_sample_requested"])
    static = report["static_checks"]
    required = {p for p in paths if (ROOT / p).is_file()
                and Path(p).suffix.lower() in {".py", ".ps1", ".json", ".js", ".cjs"}}
    require(len(static) == len(required) and {c["path"] for c in static if c["status"] == "passed"} == required,
            "Missing or failed static checks")
    proofs, skips = validate_jobs(report, expected)
    if packaged:
        control_evidence(report)
        require(report["not_run"] == [] and set(proofs) == {ci.PREFLIGHT, ci.TRANSITION, ci.VERIFY},
                "Need the complete candidate checks including both ZIPs")
    return proofs, skips


def check_delta(old, new, patch, index):
    require(patch.name.endswith(".vdelta") and index.name == "SHA256-DELTA.txt", "Wrong delta names")
    require(index.stat().st_size < 4096 and patch.stat().st_size <= delta.MAX_DELTA, "Oversized delta")
    expected = {p.name: ci.digest(p) for p in (old, patch, new)}
    rows = index.read_text(encoding="utf-8-sig").splitlines()
    require(len(expected) == 3 and len(rows) == 3 and
            set(rows) == {f"{digest}  {name}" for name, digest in expected.items()}, "Delta index mismatch")
    restored = delta.restore(old.read_bytes(), patch.read_bytes(), expected[new.name])
    require(restored == new.read_bytes(), "Restoration differs from target")
    return {patch.name: expected[patch.name], index.name: ci.digest(index)}


def candidate(report, proofs, assets, old, patch):
    check = delivery.verify_assets(assets, source_commit=report["head"])
    require(check == proofs[ci.VERIFY] and check["source_tree_verified"] is True
            and check["runtime_bundled"] is False, "Attachment verification differs from tested delivery")
    require(report["previous"]["source_commit"] == report["base"] and
            report["media"]["source_commit"] == report["head"], "Wrong media commits")
    require(check["revision"] == delivery.REVISION and check["version"] == delivery.VERSION,
            "Unexpected delivery identity")
    previous = ci.medium(old, report["previous"]["sha256"])
    targets = list(assets.glob("*-windows-x64.zip"))
    require(len(targets) == 1 and previous == report["previous"]
            and ci.medium(targets[0], check["zip_sha256"]) == report["media"], "Changed ZIP")
    preflight, transition = proofs[ci.PREFLIGHT], proofs[ci.TRANSITION]
    require(preflight["mode"] == "package" and preflight["passed"] is True and not preflight["gaps"]
            and preflight["checked"] and transition["passed"] is True and transition["checks"] > 0
            and transition["channel"] == "preview" and transition["target"]["app_sha256"] == preflight["app"]
            and transition["target"]["runtime_plan_sha256"] == preflight["runtime_plan"],
            "Invalid deployment or upgrade proof")
    files = dict(check["assets"])
    files["SHA256-DIRECT.txt"] = check["index_sha256"]
    if patch:
        files.update(check_delta(old, targets[0], patch, patch.parent / "SHA256-DELTA.txt"))
    return files


def check_remote(remote, files, head, branch):
    require(remote["draft"] is True and remote["prerelease_checked"] is True and
            remote["source_commit"] == head and remote["branch"] == branch
            and remote["head_verified"] is True, "Wrong GitHub draft or target")
    require(re.fullmatch(r"https://github\.com/axajn01-glitch/videoenging-community/releases/tag/untagged-[a-z0-9]+",
                         remote["url"]), "Wrong repository or non-draft URL")
    require(remote["attachments"] == files and files and all(SHA.fullmatch(h) for h in files.values()),
            "GitHub asset list or digest mismatch")


def decisions(report, skips, packaged, remote, old_status, status):
    before, now = acceptances(old_status), acceptances(status)
    scope, layers = ci.affected(report["changed"])
    prior = {key: before[key] for key in sorted((ci.A_ITEMS - scope) & before.keys() & now.keys())}
    missing = sorted(ci.A_ITEMS - now.keys())
    unknown = [s for s in skips if s not in OPTIONAL]
    rows = status_rows(status)
    # These assessments are engineering evidence only. Publication always requires a human decision.
    receipt = [] if packaged else ["candidate-media-not-checked"]
    if unknown:
        receipt.append("unreviewed-skips")
    if rows.get("DEFECT") != "无当前阻断缺陷":
        receipt.append("check-open-defects")
    upgrade = list(receipt)
    if missing:
        upgrade.append("review-product-evidence")
    external = [key for key in EXTERNAL if rows.get(key) != "已完成并通过"]
    preview = upgrade + external
    if not remote:
        preview.append("draft-not-compared")
    stable = list(preview)
    if rows.get("STABLE") != "已完成并通过":
        stable.append("stable-support-evidence")
    if report.get("media", {}).get("channel") != "stable":
        stable.append("not-stable-channel")
    return dict(inherited=prior, review_affected=sorted(scope & ci.A_ITEMS), missing_evidence=missing,
                layers=layers, skipped=skips, limitations=report["not_run"],
                holds={"development": [], "candidate": receipt, "update": upgrade,
                       "preview": preview, "stable": stable},
                scope="Private update checks cover the named ZIP pair, not live activation or third-party access.",
                human_review=["Confirm applicability of affected evidence and observed user flow.",
                              "Resolve external obligations before third-party distribution.",
                              "Owner decides any merge, public release or stable tag."],
                publication_authorized=False)


def evaluate(args):
    report = load(args.ci)
    packaged = args.assets is not None
    require(packaged == bool(args.previous_package), "Supply both the previous ZIP and the candidate folder")
    require(packaged or not (args.delta or args.remote), "Candidate evidence required")
    proofs, skips = inspect_ci(report, args.base, packaged)
    files = candidate(report, proofs, args.assets, args.previous_package, args.delta) if packaged else {}
    url = None
    if args.remote:
        receipt = load(args.remote)
        check_remote(receipt, files, report["head"], ci.git("symbolic-ref", "--short", "HEAD"))
        url = receipt["url"]
    source = ci.git("show", report["base"] + ":" + STATUS)
    current = ci.git("show", report["head"] + ":" + STATUS)
    result = decisions(report, skips, packaged, url, source, current)
    require(ci.git("rev-parse", "HEAD") == report["head"] and
            not ci.git("status", "--porcelain", "--untracked-files=all"), "Source changed during gate")
    result.update(base=report["base"], head=report["head"], tree=report["tree"],
                  scenario=args.scenario, ci_sha256=ci.digest(args.ci), files=files,
                  remote_receipt_url=url, test_files=len(report["checks"]),
                  local_controls=sorted(LOCAL_CONTROLS) if packaged else [],
                  external_review=status_rows(current),
                  static_checks=len(report["static_checks"]),
                  result="hold" if result["holds"][args.scenario] else "technical-checks-complete")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="previous verified source revision")
    parser.add_argument("--ci", type=Path, required=True, help="local maintenance.py report")
    parser.add_argument("--scenario", choices=CASES, required=True)
    parser.add_argument("--assets", type=Path, help="verified five-file candidate directory")
    parser.add_argument("--previous-package", type=Path)
    parser.add_argument("--delta", type=Path, help="optional .vdelta beside SHA256-DELTA.txt")
    parser.add_argument("--remote", type=Path, help="independently observed GitHub draft metadata and digests")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = evaluate(args)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        require(args.output.suffix.lower() == ".json", "Expected JSON output")
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(text + "\n")
    print(text)
    return 3 if result["result"] == "hold" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f"Release check failed: {error}")
