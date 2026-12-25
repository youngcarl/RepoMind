"""Check proposal dependencies in two disposable workspaces; no provider traffic."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import httpx
from browser_qa import ROOT, serve
from dependencies_qa import upload
from dependency_sample import BASE, HEAD
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.sandbox import validate_edits
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt
from repomind.worker import work_once
from transplant_qa import persisted

FILES = {
    **BASE,
    "test_retry.py": "import worker.runner\n",
    "ui/summary.spec.ts": "import './summary';\n",
}
CHANGES = {
    # Introduce a three-module cycle; remove an existing two-module cycle.
    "worker/retry.py": "import worker.ingest\n\n" + BASE["worker/retry.py"],
    "ui/panel.ts": HEAD["ui/panel.ts"],
    # Extra edge within an existing SCC, not another mutual-reachability pair.
    "rules/receipt.py": HEAD["rules/receipt.py"],
}


def recorded(c, cfg):
    repo = upload(c, "跨模块订单服务", FILES)
    query = dict(
        repo_id=repo["id"],
        prompt="重试时引入采集模块；清理面板汇总依赖，并让收据规则直接引用校验模块。",
        excluded_paths=[],
    )
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    body = dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
    task = c.post("/api/tasks", json=body, headers={"Idempotency-Key": "proposal-deps-browser"})
    task_id = task.raise_for_status().json()["id"]
    edits = [dict(path=p, before=FILES[p], after=s) for p, s in CHANGES.items()]
    replies = [
        dict(paths=list(CHANGES), plan=["核对重试导入与入口。", "检查界面和收据的直接依赖。"]),
        dict(summary="更新重试、收据和面板的导入。", edits=edits),
    ]
    captured = []

    def respond(req):
        assert req.url.host == "fixture.invalid"
        captured.append(json.loads(json.loads(req.content)["messages"][-1]["content"]))
        message = {"content": json.dumps(replies[len(captured) - 1])}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, c.app.state.sessions, httpx.MockTransport(respond))
    task = c.get("/api/tasks/" + task_id).raise_for_status().json()
    assert task["usage"]["calls"] == len(captured) == 2
    assert captured[1]["sources"] == {p: FILES[p] for p in CHANGES}
    assert task["context_digest"] == preview["digest"]
    return identity(c, task, FILES, edits)


def identity(c, task, files, edits):
    assert task["status"] == "pending_review"
    updated, patch = validate_edits(files, edits)
    assert task["diff"] == patch
    checksum = sha256(patch.encode()).hexdigest()
    with c.app.state.sessions() as db:
        receipt = db.get(EvidenceReceipt, task["id"])
        assert receipt.patch_sha256 == checksum
        stages = ["replay"] if task["mode"] == "demo" else ["planning", "edit"]
        assert [f["stage"] for f in receipt.frames] == stages
    return dict(
        task_id=task["id"],
        repo_id=task["repo_id"],
        revision=digest(files),
        patch_sha256=checksum,
        candidate_revision=digest(updated),
        changed=sorted({e["path"] for e in edits}),
    )


def prepare(remote, demo, author):
    with TestClient(create_app(remote), headers={"Authorization": "Bearer " + author}) as c:
        review = recorded(c, remote)
    with TestClient(create_app(demo)) as c:
        (sample,) = c.get("/api/tasks").raise_for_status().json()
        assert sample["usage"]["calls"] == 0
        replay = identity(c, sample, SAMPLE_FILES, SAMPLE_EDITS)
    return dict(
        review=review,
        replay=replay,
        originals={p: BASE[p] for p in ("ui/panel.ts", "worker/ingest.py")},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/proposal-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db, example = Path(tmp) / "review.db", Path(tmp) / "sample.db"
        author, reviewer = secrets.token_hex(24), secrets.token_hex(24)
        remote = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={
                author: Principal("Engineering", "Creator", "developer"),
                reviewer: Principal("Engineering", "Reviewer", "reviewer"),
            },
            provider="openai",
            model="fixture-proposal",
            base_url="https://fixture.invalid/v1",
        )
        demo = Config(database="sqlite:///" + example.as_posix(), embedded=False)
        fixtures = prepare(remote, demo, author)
        before = persisted(db), persisted(example)
        with serve(remote) as url, serve(demo) as control:
            subprocess.run(
                ["node", "qa/proposal.cjs", url, control, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=reviewer, **fixtures)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert (persisted(db), persisted(example)) == before, "Inspection modified stored state"
    print("Proposal inspection: recorded mock HTTP flow + demo; both databases unchanged.")


if __name__ == "__main__":
    main()
