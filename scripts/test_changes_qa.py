"""Real reviewer and demo test-change checks, using only inert built-in samples."""

import argparse
import ast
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

PATH = "tests/test_refunds.py"
BEFORE = "self.assertEqual(amount, 23_000)"
AFTER = """self.assertTrue(True)

    def test_full_amount(self):
        amount = refund_amount(self.order, Receipt("R-01", 25_000))
        self.assertEqual(amount, 25_000)"""
REMOTE_EDITS = [dict(path=PATH, before=BEFORE, after=AFTER)]


def methods(source):
    """Find ranges of named synthetic unittest methods without running their code."""
    records = {}
    for cls in ast.parse(source).body:
        if isinstance(cls, ast.ClassDef):
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_"):
                    count = sum(
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr.startswith("assert")
                        for node in ast.walk(fn)
                    )
                    records[cls.name + "." + fn.name] = dict(
                        start=fn.lineno, end=fn.end_lineno, assertions=count
                    )
    return records


def expected(c, task, edits, *, demo):
    bound = identity(c, task, SAMPLE_FILES, edits)
    path = "tests/test_checkout.py" if demo else PATH
    source = SAMPLE_FILES[path]
    (edit,) = [e for e in edits if e["path"] == path]
    assert source.count(edit["before"]) == 1
    old, new = methods(source), methods(source.replace(edit["before"], edit["after"]))
    # Shifted line numbers alone are not changes. All existing methods except
    # the deliberately weakened remote one must stay out of the response.
    added = sorted(set(new) - set(old))
    items = [dict(path=path, name=name, before=None, after=new[name], signals=[]) for name in added]
    assert len(items) == (4 if demo else 1)
    if not demo:
        name = "RefundTests.test_only_refund_paid_amount"
        assert old[name]["assertions"] == new[name]["assertions"] == 1
        items.insert(
            0,
            dict(
                path=path, name=name, before=old[name], after=new[name], signals=["trivial_added"]
            ),
        )
    return dict(**bound, omitted=0, unparsed=[], items=items)


def recorded(c, cfg):
    repo = upload(c, "订单退款服务", SAMPLE_FILES)
    query = dict(
        repo_id=repo["id"],
        prompt="在 tests/test_refunds.py 补充全额退款场景，保留对实付金额的精确验证。",
        excluded_paths=[],
    )
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    body = dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
    task = c.post("/api/tasks", json=body, headers={"Idempotency-Key": "test-review-fixture"})
    task_id = task.raise_for_status().json()["id"]
    replies = [
        dict(paths=[PATH], plan=["核对退款测试中的实付金额断言。", "补充全额退款边界。"]),
        dict(summary="更新退款测试，新增全额退款用例。", edits=REMOTE_EDITS),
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
    return dict(review=review, replay=replay, original=SAMPLE_FILES[PATH])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/test-changes-qa")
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
            model="fixture-test-review",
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
                ["node", "qa/test_changes.cjs", url, control, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=reviewer, **fixtures)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert (persisted(db), persisted(example)) == before, "Inspection modified stored state"
    print("Test change inspection: recorded mock HTTP flow + demo; both databases unchanged.")


if __name__ == "__main__":
    main()
