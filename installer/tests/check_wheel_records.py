"""Offline, no expansion. Exercise all 75 inventory plans using installed recorded digests."""
from pathlib import Path
import argparse
import csv
import hashlib
import importlib.util
import io
import json
import zipfile

p = Path(__file__).resolve().with_name("wheel_source.py")
if not p.is_file():
    p = p.parent.parent / "direct" / p.name
spec = importlib.util.spec_from_file_location("wheel_source", p)
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class MetadataView:
    """View of installed RECORD, minus installer references, as wheel metadata only."""

    def __init__(self, archive, wheel, root):
        self.members = []
        record = wheel["dist_info"] + "/RECORD"
        original = archive.read(root + "/" + record)
        assert original and hashlib.sha256(original).hexdigest() == wheel["record_sha256"]
        assert hashlib.sha256(archive.read(root + "/" + wheel["dist_info"] + "/METADATA")).hexdigest() == wheel["metadata_sha256"]
        rows = []
        for row in csv.reader(io.StringIO(original.decode("utf-8"))):
            name = row[0].replace("\\", "/")
            if row in wheel["references"]:
                continue
            info = zipfile.ZipInfo(name)
            info.file_size = archive.getinfo(root + "/" + name).file_size
            self.members.append(info)
            rows.append(row)
        self.raw = w._csv_bytes(rows)
        self.installed = original

    def infolist(self):
        return self.members

    def read(self, _entry):
        return self.raw


def verify(runtime):
    plan = w.read_lock()
    totals = {k: {} for k in plan["groups"]}
    with zipfile.ZipFile(runtime) as z:
        for wheel in plan["wheels"]:
            group = wheel["group"]
            view = MetadataView(z, wheel, plan["groups"][group]["root"])
            contents, name, installed = w._plan(view, wheel)
            assert installed == view.installed
            rows = {n: (digest, inf.file_size) for n, (inf, digest) in contents.items()}
            rows[name] = (hashlib.sha256(installed).digest(), len(installed))
            assert len(rows) == wheel["files"] and sum(s for _, s in rows.values()) == wheel["bytes"]
            totals[group].update(rows)
    return {"verification": "installed metadata only; no original wheels or binaries fetched or rehashed",
            "wheels": len(plan["wheels"]),
            "groups": {k: w._verify(totals[k], spec) for k, spec in plan["groups"].items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runtime", type=Path)
    print(json.dumps(verify(parser.parse_args().runtime), indent=2))
