"""Prove cross-snapshot trial application is read-only, using a disposable demo DB."""

import argparse
import io
import json
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.sandbox import validate_edits
from repomind.snapshots import digest

PRICE = "shop/pricing.py"
HEADER = "# Orbit Shop · release branch\n# Local change retained\n# Amounts in cents\n\n"


def targets():
    shifted = {**SAMPLE_FILES, "docs/release.md": "# 新分支独有的说明\n"}
    for path in {edit["path"] for edit in SAMPLE_EDITS}:
        shifted[path] = HEADER + shifted[path]
    # Independent oracle: re-run the exact source edits on the *target* instead
    # of using the trial endpoint or shifting the original unified diff by hand.
    applied, expected_diff = validate_edits(shifted, SAMPLE_EDITS)
    conflict = {**shifted, PRICE: shifted[PRICE].replace("    return 0", "    return 125")}
    blocked = {**shifted, PRICE: "rate = )\n" + shifted[PRICE]}
    return {
        "ready": ("orbit-release", shifted),
        "already_applied": ("orbit-backported", applied),
        "conflict": ("orbit-other-discount", conflict),
        "blocked": ("orbit-broken-syntax", blocked),
    }, expected_diff


def upload(client, label, files):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in files.items():
            z.writestr(path, text)
    response = client.post("/api/repos", files={"file": (label + ".zip", source.getvalue())})
    repo = response.raise_for_status().json()
    assert repo["revision"] == digest(files)
    return {"target_id": repo["id"], "target_revision": repo["revision"]}


def prepare(client):
    (task,) = client.get("/api/tasks").raise_for_status().json()
    assert task["mode"] == "demo" and task["status"] == "pending_review"
    patch = sha256(task["diff"].encode()).hexdigest()
    decision = dict(decision="approve", comment="核对优惠边界和退款逻辑", patch_sha256=patch)
    path = "/api/tasks/" + task["id"]
    review = client.post(path + "/review", headers={"X-Demo-Role": "reviewer"}, json=decision)
    approved = review.raise_for_status().json()
    assert approved["status"] == "approved" and approved["usage"]["calls"] == 0
    data, expected_diff = targets()
    assert expected_diff != task["diff"]
    return {
        "task": task["id"],
        "base": task["repo_id"],
        "offset": HEADER.count("\n"),
        "binding": dict(base_revision=digest(SAMPLE_FILES), patch_sha256=patch),
        "targets": {name: upload(client, *fixture) for name, fixture in data.items()},
        "expectedDiff": expected_diff,
    }


def state(client, task):
    path = "/api/tasks/" + task
    return tuple(
        client.get(url).raise_for_status().content
        for url in (
            "/api/tasks",
            "/api/repos",
            path + "/events",
            path + "/snapshot",
            path + "/handoff",
        )
    )


def persisted(db):
    # A full logical comparison also catches writes not visible in API summaries.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return sha256("\n".join(conn.iterdump()).encode()).digest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/transplant-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before running this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "transplant.db"
        cfg = Config(database="sqlite:///" + db.as_posix(), embedded=False, verify_sample=False)
        with TestClient(create_app(cfg)) as client:
            fixture = prepare(client)
            original = state(client, fixture["task"])
        checksum = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/transplant.cjs", url, out],
                input=json.dumps(fixture).encode(),
                cwd=ROOT,
                check=True,
                timeout=90,
            )
        assert persisted(db) == checksum, "Trial application changed stored records"
        with TestClient(create_app(cfg)) as client:
            assert state(client, fixture["task"]) == original
    print(
        "Cold restart: tasks, repo catalog, events, derivation, handoff and database rows unchanged."
    )


if __name__ == "__main__":
    main()
