"""Check the evidence UI against outbound fixture payloads, never a real provider."""

import argparse
import io
import json
import secrets
import subprocess
import tempfile
import zipfile
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import httpx
from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PLAN, SAMPLE_SUMMARY
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt
from repomind.worker import work_once
from sqlalchemy import delete
from transplant_qa import persisted

PRICE = "shop/pricing.py"
TEST = "tests/test_checkout.py"


def large_fixture():
    # The context boundary falls inside a line; non-BMP characters expose UTF-16
    # vs Unicode scalar indexing mistakes. The planner snippet is truncated too.
    def pad(label, n):
        return "".join(
            f"# {label} {i:04} · 演示版本 📦 仅作顺序标记，保留原始记录。\n" for i in range(n)
        )

    source = SAMPLE_FILES[PRICE].replace(
        '    """返回整单优惠额', "    # " + "跨区间核对📦" * 192 + '\n    """返回整单优惠额'
    )
    return {**SAMPLE_FILES, PRICE: pad("前置", 189) + source + pad("后置", 315)}


def span(files, path, text, pinned, line=None):
    source = files[path]
    if line is None:
        assert source.count(text) == 1
        left = source.index(text)
    else:
        left = sum(map(len, source.splitlines(keepends=True)[: line - 1]))
    last = left + len(text) - 1
    assert text and source[left : last + 1] == text
    return dict(
        path=path,
        characters=len(text),
        sha256=sha256(text.encode()).hexdigest(),
        start=source.count("\n", 0, left) + 1,
        end=source.count("\n", 0, last) + 1,
        start_column=left - source.rfind("\n", 0, left),
        end_column=last - source.rfind("\n", 0, last),
        pinned=path in pinned,
    )


def expected(task, files, sources, refs, attempts, pins=()):
    return dict(
        task_id=task["id"],
        repo=task["repo_id"],
        mode=task["mode"],
        attempts=attempts,
        patch_sha256=sha256(task["diff"].encode()).hexdigest(),
        revision=digest(files),
        windows=[span(files, path, text, pins) for path, text in sources.items()],
        retrieval=[span(files, r["path"], r["snippet"], pins, r["start"]) for r in refs],
    )


def remote(client, cfg, files, request, key):
    task = client.post("/api/tasks", json=request, headers={"Idempotency-Key": key})
    url = "/api/tasks/" + task.raise_for_status().json()["id"]
    captured = []
    replies = [
        {"paths": [TEST], "plan": SAMPLE_PLAN},
        {
            "summary": "检查另一个锚点",
            "edits": [dict(path=PRICE, before="absent_line", after="return 1")],
        },
        {"summary": SAMPLE_SUMMARY, "edits": SAMPLE_EDITS},
    ]

    def respond(req):
        assert req.url.host == "fixture.invalid"
        payload = json.loads(json.loads(req.content)["messages"][-1]["content"])
        captured.append(payload)
        message = {"content": json.dumps(replies[len(captured) - 1])}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, client.app.state.sessions, httpx.MockTransport(respond))
    task = client.get(url).raise_for_status().json()
    assert task["status"] == "pending_review" and task["usage"]["calls"] == 3
    planning, first, repaired = captured
    assert first["sources"] == repaired["sources"] and repaired["diagnostic"]
    assert set(first["sources"]) == {PRICE, TEST}
    assert planning["pinned_paths"] == [PRICE]
    return expected(task, files, first["sources"], planning["evidence"], 2, [PRICE])


def prepare(client, cfg, reviewer):
    seed(cfg, client.app.state.sessions)
    (demo,) = client.get("/api/tasks").raise_for_status().json()
    assert demo["status"] == "pending_review" and demo["usage"]["calls"] == 0
    replay = expected(
        demo, SAMPLE_FILES, {p: SAMPLE_FILES[p] for p in (PRICE, TEST)}, demo["refs"], 1
    )
    files = large_fixture()
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in files.items():
            z.writestr(path, text)
    upload = client.post("/api/repos", files={"file": ("orbit-evidence.zip", source.getvalue())})
    repo = upload.raise_for_status().json()
    assert repo["revision"] == digest(files)
    query = dict(
        repo_id=repo["id"],
        prompt="调整 discount_for 的退款和满减规则，补充 CheckoutTests。",
        pinned_paths=[PRICE],
        excluded_paths=["shop/refunds.py"],
    )
    preview = client.post("/api/context/preview", json=query).raise_for_status().json()
    request = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
    recorded = remote(client, cfg, files, request, "evidence-fixture")
    (window,) = [s for s in recorded["windows"] if s["pinned"]]
    assert window["characters"] == 11000 and window["start_column"] > 1
    assert any(s["characters"] == 1100 for s in recorded["retrieval"])
    # Exercise approved metadata as well as pending-review demo and historical tasks.
    url = "/api/tasks/" + recorded["task_id"]
    decision = dict(
        decision="approve", comment="复核优惠金额和退款边界", patch_sha256=recorded["patch_sha256"]
    )
    approved = client.post(
        url + "/review", headers={"Authorization": "Bearer " + reviewer}, json=decision
    )
    assert approved.raise_for_status().json()["status"] == "approved"
    historical = remote(client, cfg, files, request, "historical-fixture")
    # Only this disposable copy simulates a pre-receipt task; no unrelated rows.
    with client.app.state.sessions.begin() as db:
        removed = db.execute(
            delete(EvidenceReceipt).where(EvidenceReceipt.task_id == historical["task_id"])
        )
        assert removed.rowcount > 0
    return dict(replay=replay, recorded=recorded, unavailable=historical)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/evidence-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "evidence.db"
        token, reviewer = secrets.token_hex(24), secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={
                token: Principal("Studio", "Alex", "developer"),
                reviewer: Principal("Studio", "Morgan", "reviewer"),
            },
            provider="openai",
            model="fixture-evidence",
            base_url="https://fixture.invalid/v1",
        )
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + token}) as client:
            cases = prepare(client, cfg, reviewer)
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/evidence.cjs", url, out],
                cwd=ROOT,
                check=True,
                timeout=100,
                input=json.dumps(dict(token=token, cases=cases)).encode(),
            )
        assert persisted(db) == before, "Opening evidence changed stored data"
    print("Replay + mock plan/edit/repair + missing receipt: no database changes.")


if __name__ == "__main__":
    main()
