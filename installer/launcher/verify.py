"""Validate a standalone EXE delivery and its two distinct commit identities."""
import argparse
import json
from pathlib import Path
import re
import zipfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build import (EXE, HERE, INDEX_SHA, MEDIA_NAME, PAYLOAD_COMMIT, PAYLOAD_SHA, SCRIPTS, VERSION,
                   clean, git, require, sha, verify_delivery, verify_media, worker)


def record(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verify(args):
    meta = record(args.build)
    commit = meta["launcher_commit"]
    clean(commit)
    payload = verify_media(args.assets)
    hashes = meta["files"]
    source = "videoenging-launcher-"+VERSION+"-source.zip"
    require(set(hashes) == {EXE, "INSTALL.md", source, verify_delivery.NOTICES}, "Unexpected release attachments")
    index = "".join(v+"  "+k+"\n" for k,v in sorted(hashes.items(), key=lambda row: row[0].casefold())).encode()
    require((args.folder/"SHA256SUMS.txt").read_bytes() == index and meta["index_sha256"] == sha(index), "Hash index")
    files = dict(hashes, **{"SHA256SUMS.txt":sha(index)})
    require({p.name:sha(p.read_bytes()) for p in args.folder.iterdir()} == files, "Incorrect release folder")
    require(meta["launcher_version"] == VERSION and meta["exe_sha256"] == files[EXE] and
            files["INSTALL.md"] == sha((HERE/"INSTALL.md").read_bytes()) and
            files[verify_delivery.NOTICES] == payload["notices_sha256"], "Launcher delivery binding")
    with zipfile.ZipFile(args.folder/source) as z:
        require(z.comment == commit.encode() and not z.testzip(), "Source package identity")
        verify_delivery.check_source_tree(commit,{n:z.read(n) for n in z.namelist() if not n.endswith("/")})
    expected = {n:sha((HERE/n).read_bytes()) for n in SCRIPTS}
    expected.update({"setup.ps1":sha(worker(args.assets)), "Release.zip":PAYLOAD_SHA})
    require(meta["resources"] == expected and meta["payload_commit"] == PAYLOAD_COMMIT and
            meta["payload_manifest"] == payload["manifest_sha256"], "Embedded resource identity")
    package = record(args.package_check)
    require(package["exe"] == files[EXE] and package["passed"] is True and len(package["tests"]) >= 22 and
            package["launcher_commit"] == commit and package["payload_manifest"] == payload["manifest_sha256"],
            "Missing executable resource and isolation checks")
    updates = args.update_check.read_text(encoding="utf-8-sig").strip()
    require(re.fullmatch(r"Update checks passed: [1-9][0-9]+", updates), "Missing updater tests")
    dev = record(args.launcher_gate)
    old = record(args.payload_gate)
    require(dev["head"] == commit and dev["base"] == PAYLOAD_COMMIT and dev["scenario"] == "development"
            and dev["result"] == "technical-checks-complete" and not dev["holds"]["development"],
            "Missing current source gate")
    require(old["head"] == PAYLOAD_COMMIT and old["scenario"] == "preview" and not old["holds"]["preview"]
            and old["result"] == "technical-checks-complete" and old["files"][MEDIA_NAME] == PAYLOAD_SHA
            and old["files"]["SHA256-DIRECT.txt"] == INDEX_SHA, "Missing two-media and remote review for inner delivery")
    ui = record(args.window)
    require(ui["passed"] is True and ui["exe_sha256"] == files[EXE] and ui["manifest"] == meta["payload_manifest"]
            and ui["source_commit"] == commit and ui["consent"] is False and ui["install"] is False,
            "Real EXE inspection not bound to this release")
    if args.remote:
        actual = record(args.remote)
        require(actual["source_commit"] == commit and actual["attachments"] == files and actual["draft"] is True
                and actual["prerelease_checked"] is True and actual["head_verified"] is True
                and actual["branch"] == git("branch","--show-current").decode().strip() and
                re.fullmatch(r"https://github\.com/axajn01-glitch/videoenging-community/releases/tag/untagged-[0-9a-z]+",
                             actual["url"]), "Draft does not match verified files")
    clean(commit)
    return dict(result="passed", phase="draft" if args.remote else "local", launcher_commit=commit,
                payload_commit=PAYLOAD_COMMIT, payload_manifest=meta["payload_manifest"], attachments=files,
                package_checks=len(package["tests"]), updater=updates, source_checks=dev["test_files"],
                source_limitations=dev["limitations"], real_hardware_ready=package["ready"],
                scope="Standalone EXE, delivery identity, isolation and UI. No GPU generation or user acceptance.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ["build","folder","assets","package-check","update-check","launcher-gate","payload-gate","window"]:
        parser.add_argument("--"+option, required=True, type=Path)
    parser.add_argument("--remote",type=Path)
    print(json.dumps(verify(parser.parse_args()),ensure_ascii=False,indent=2))
