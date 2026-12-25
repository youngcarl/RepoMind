"""Start independent narrowed work after synthetic edit and repair stops in Chrome."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
from browser_qa import ROOT, serve
from dependencies_qa import upload
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from stop_qa import HIDDEN, PATHS, PROMPT, SECRET, sample, submit

NEW = "只修改 beta.md 的标题，参考 gamma.md 的边界。"
EXCLUDED = sorted([HIDDEN, PATHS[0]])
PINNED = [PATHS[1]]


def snapshot(c, tid):
    root = "/api/tasks/" + tid
    return [
        c.get(root + s).raise_for_status().json() for s in ("", "/context", "/events", "/attempts")
    ]


def seed(c, cfg):
    rows = {}
    for minimum, labels in ((48001, ("edit", "legacy")), (47000, ("repair",))):
        files, body = sample(minimum)
        repo = upload(c, "结算规则 · " + labels[0], files)
        for label in labels:
            row = submit(c, cfg, repo, body, label)
            rows[label] = dict(repo=repo["id"], id=row["id"], digest=row["scope"])
    before = {r["id"]: snapshot(c, r["id"]) for r in rows.values()}
    for task, scope, _, _ in before.values():
        assert scope["digest"] == task["context_digest"]
        assert scope["pinned_paths"] == list(PATHS[:2]) and scope["excluded_paths"] == [HIDDEN]
    assert c.get("/api/quota").raise_for_status().json()["used"] == 4
    return before, dict(
        rows=rows,
        prompt=PROMPT,
        changed=NEW,
        secret=SECRET,
        pins=list(PATHS[:2]),
        excluded=[HIDDEN],
        nextPins=PINNED,
        nextExcluded=EXCLUDED,
    )


def verify(c, before, rows):
    tasks = c.get("/api/tasks").raise_for_status().json()
    fresh = [task for task in tasks if task["id"] not in before]
    assert len(tasks) == 5 and len(fresh) == 2
    assert {task["repo_id"] for task in fresh} == {rows[k]["repo"] for k in ("edit", "repair")}
    for task in fresh:
        assert task["status"] == "queued" and task["mode"] == "remote"
        assert task["prompt"] == NEW and task["usage"]["calls"] == 0
        assert not task.get("retry_of") and not task.get("revision_of")
        current = c.get("/api/tasks/" + task["id"] + "/context").raise_for_status().json()
        assert current["digest"] == task["context_digest"]
        assert current["pinned_paths"] == PINNED and current["excluded_paths"] == EXCLUDED
        assert not set(EXCLUDED).intersection(current["inventory"])
        assert SECRET not in json.dumps(current)
    assert c.get("/api/quota").raise_for_status().json()["used"] == 4
    for tid, old in before.items():
        assert snapshot(c, tid) == old, "Independent submission changed the original task"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/rescope-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist first")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        token, peer = secrets.token_hex(24), secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + (Path(tmp) / "rescope.db").as_posix(),
            demo=False,
            embedded=False,
            provider="openai",
            model="fixture",
            base_url="https://fixture.invalid",
            keys={
                token: Principal("Lab", "Author", "developer"),
                peer: Principal("Lab", "Peer", "developer"),
            },
        )
        headers = {"Authorization": "Bearer " + token}
        with patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network disabled")
        ):
            with TestClient(create_app(cfg), headers=headers) as c:
                before, data = seed(c, cfg)
            # No embedded worker, model credentials or worker after fixture setup.
            with serve(cfg) as url:
                subprocess.run(
                    ["node", "qa/rescope.cjs", url, out],
                    cwd=ROOT,
                    check=True,
                    input=json.dumps(dict(token=token, peer=peer, **data)).encode(),
                    timeout=100,
                    env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
                )
            with TestClient(create_app(cfg), headers=headers) as c:
                verify(c, before, data["rows"])
    print("Two independent queued tasks; old scopes, attempts, events, tasks and usage unchanged.")


if __name__ == "__main__":
    main()
