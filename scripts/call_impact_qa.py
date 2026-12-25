"""Real reviewer and demo call-site compatibility checks, using only inert built-in samples."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
from browser_qa import ROOT, serve
from dependencies_qa import upload
from fastapi.testclient import TestClient
from proposal_qa import identity
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.worker import work_once
from transplant_qa import persisted

PATH = "shop/pricing.py"
BEFORE = "def quote(order: Order) -> Quote:"
AFTER = "def quote(*, order: Order) -> Quote:"
REMOTE_EDITS = [dict(path=PATH, before=BEFORE, after=AFTER)]
CALLERS = {"shop/checkout.py": 11, "tests/test_checkout.py": 19}


def expected(c, task, edits, *, demo):
    bound = identity(c, task, SAMPLE_FILES, edits)
    # Use the known sample locations as an independent oracle. An unchanged
    # import graph is not sufficient evidence that these calls are compatible.
    items = []
    if not demo:
        assert SAMPLE_FILES[PATH].splitlines()[22] == BEFORE
        calls = []
        for path, line in CALLERS.items():
            assert "quote(order)" in SAMPLE_FILES[path].splitlines()[line - 1]
            calls.append(dict(path=path, line=line, status="incompatible"))
        items.append(
            dict(
                path=PATH,
                name="quote",
                before=dict(line=23, signature="quote(order)"),
                after=dict(line=23, signature="quote(*, order)"),
                calls=calls,
                omitted=0,
            )
        )
    return dict(**bound, omitted=0, unparsed=[], items=items)


def recorded(c, cfg):
    repo = upload(c, "订单计价服务", SAMPLE_FILES)
    query = dict(
        repo_id=repo["id"],
        prompt="优化 shop/pricing.py 中 quote 的参数接口，保持现有调用兼容。",
        excluded_paths=[],
        pinned_paths=[PATH],
    )
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    body = dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
    task = c.post("/api/tasks", json=body, headers={"Idempotency-Key": "call-impact-fixture"})
    task_id = task.raise_for_status().json()["id"]
    replies = [
        dict(paths=[PATH], plan=["核对计价入口。", "调整订单参数绑定方式。"]),
        dict(summary="调整 quote 签名，订单参数改为仅限关键字传递。", edits=REMOTE_EDITS),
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
    assert captured[1]["sources"] == {PATH: SAMPLE_FILES[PATH]}
    assert task["context_digest"] == preview["digest"]
    return expected(c, task, REMOTE_EDITS, demo=False)


def prepare(remote, demo, author):
    with TestClient(create_app(remote), headers={"Authorization": "Bearer " + author}) as c:
        review = recorded(c, remote)
    with TestClient(create_app(demo)) as c:
        (sample,) = c.get("/api/tasks").raise_for_status().json()
        assert sample["usage"]["calls"] == 0
        replay = expected(c, sample, SAMPLE_EDITS, demo=True)
    return dict(
        review=review, replay=replay, original={p: SAMPLE_FILES[p] for p in (PATH, *CALLERS)}
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/call-impact-qa")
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
            model="fixture-call-impact",
            base_url="https://fixture.invalid/v1",
        )
        demo = Config(database="sqlite:///" + example.as_posix(), embedded=False)
        with patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network disabled")
        ):
            fixtures = prepare(remote, demo, author)
        before = persisted(db), persisted(example)
        with serve(remote) as url, serve(demo) as control:
            subprocess.run(
                ["node", "qa/call_impact.cjs", url, control, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=reviewer, **fixtures)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert (persisted(db), persisted(example)) == before, "Inspection modified stored state"
    print("Call impact inspection: recorded mock HTTP flow + demo; both databases unchanged.")


if __name__ == "__main__":
    main()
