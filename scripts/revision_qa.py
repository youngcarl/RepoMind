"""Run the review/revision lifecycle on an isolated API with synthetic replies."""

import argparse
import io
import json
import secrets
import subprocess
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path
from threading import Timer

import httpx
from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PLAN, SAMPLE_SUMMARY
from repomind.worker import work_once

PARENT = "结算增加满 200 减 20 的单次优惠，补充门槛测试。"
REVISED = "保留单次优惠和门槛用例；退款状态不优惠，补充退款说明，保持下单错误提示不变。"
COMMENT = "复核 R-417：退款订单不能再次使用优惠，也请移除无关的提示语修改。"
DISCUSSION = "行讨论 T-263：请检查这里是否遗漏退款分支。"
SCOPE = {"pinned_paths": ["shop/pricing.py"], "excluded_paths": ["shop/receipts.py"]}
PRICE, DISCOUNT, TEST = SAMPLE_EDITS
PRIOR = [
    PRICE,
    {**DISCOUNT, "after": DISCOUNT["after"].replace("status == OrderStatus.REFUNDED or ", "")},
    TEST,
    dict(path="shop/checkout.py", before="order is not payable", after="checkout is not payable"),
]
CURRENT = [
    *SAMPLE_EDITS,
    dict(
        path="shop/refunds.py",
        before="退款金额取实际付款收据，不重新计价。",
        after="退款以实付金额为准，不再触发优惠计算。",
    ),
]


def worker(cfg, sessions, *, child):
    edits = CURRENT if child else PRIOR
    paths = sorted({e["path"] for e in edits})
    calls = []
    replies = [
        {"paths": paths, "plan": SAMPLE_PLAN},
        {"summary": SAMPLE_SUMMARY if child else "新增门槛优惠和结算用例。", "edits": edits},
    ]

    def respond(req):
        assert req.url.host == "fixture.invalid"
        body = json.loads(req.content)
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(payload)
        assert payload["task"] == (REVISED if child else PARENT)
        rendered = json.dumps(body, ensure_ascii=False)
        for marker in ("R-417", "T-263", COMMENT, DISCUSSION, "rejection_digest", "revision_of"):
            assert marker not in rendered, "Private review data appeared in provider input"
        message = {"content": json.dumps(replies[len(calls) - 1])}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    settings = replace(cfg, keys={}, key="fixture-only")
    assert work_once(settings, sessions, httpx.MockTransport(respond))
    plan, edit = calls
    assert plan["pinned_paths"] == SCOPE["pinned_paths"]
    assert not set(SCOPE["excluded_paths"]).intersection(plan["inventory"])
    # A revision starts from the original baseline, not the rejected working tree.
    assert edit["sources"] == {p: SAMPLE_FILES[p] for p in paths}


def prepare(client, cfg, tokens):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as z:
        for path, body in SAMPLE_FILES.items():
            z.writestr(path, body)
    upload = client.post("/api/repos", files={"file": ("orbit-shop.zip", source.getvalue())})
    repo = upload.raise_for_status().json()
    query = dict(repo_id=repo["id"], prompt=PARENT, **SCOPE)
    preview = client.post("/api/context/preview", json=query).raise_for_status().json()
    task = client.post(
        "/api/tasks",
        json=dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True),
        headers={"Idempotency-Key": "revision-parent"},
    )
    parent = task.raise_for_status().json()["id"]
    worker(cfg, client.app.state.sessions, child=False)
    root = "/api/tasks/" + parent
    task = client.get(root).raise_for_status().json()
    assert task["status"] == "pending_review"
    thread = client.get(root + "/threads").raise_for_status().json()
    anchor = dict(
        path="shop/pricing.py",
        side="old",
        line=19,
        body=DISCUSSION,
        revision=thread["revision"],
        patch_sha256=thread["patch_sha256"],
    )
    client.post(
        root + "/threads", json=anchor, headers={"Authorization": "Bearer " + tokens["reviewer"]}
    ).raise_for_status()
    return dict(
        tokens=tokens,
        parent=parent,
        revision=repo["revision"],
        query=query,
        revised=REVISED,
        previous=preview["digest"],
        comment=COMMENT,
        discussion=DISCUSSION,
        prior=thread["patch_sha256"],
    )


def browser(url, out, data, cfg, sessions):
    # Pause between enqueue and dispatch. No background worker or test-only API.
    with subprocess.Popen(
        ["node", "qa/revision.cjs", url, out],
        cwd=ROOT,
        text=True,
        encoding="utf8",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        timer = Timer(105, proc.kill)
        timer.start()
        try:
            print(json.dumps(data), file=proc.stdin, flush=True)
            assert proc.stdout.readline().strip() == "queued", "Browser stopped before revision"
            worker(cfg, sessions, child=True)
            print("processed", file=proc.stdin, flush=True)
            if proc.wait() != 0:
                raise RuntimeError("Browser revision checks failed")
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def check_history(client, parent_id):
    tasks = {t["id"]: t for t in client.get("/api/tasks").raise_for_status().json()}
    assert len(tasks) == 2
    parent = tasks[parent_id]
    child = tasks[parent["revision_id"]]
    assert parent["status"] == "rejected" and parent["review"]["comment"] == COMMENT
    assert child["status"] == "approved" and child["revision_of"] == parent_id
    assert child["repo_id"] == parent["repo_id"] and child["prompt"] == REVISED
    assert parent["context_digest"] != child["context_digest"]
    assert parent["usage"]["calls"] == child["usage"]["calls"] == 2
    original = "/api/tasks/" + parent_id
    current = "/api/tasks/" + child["id"]
    assert client.get(original + "/patch").status_code == 409
    assert client.get(current + "/patch").raise_for_status().text == child["diff"]
    threads = client.get(original + "/threads").raise_for_status().json()["threads"]
    assert threads[0]["messages"][0]["body"] == DISCUSSION and not threads[0]["resolved_at"]
    assert client.get(current + "/threads").raise_for_status().json()["threads"] == []
    assert len(client.get("/api/repos").raise_for_status().json()) == 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/revision-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tokens = {name: secrets.token_hex(24) for name in ("author", "reviewer", "peer")}
        cfg = Config(
            database=f"sqlite:///{Path(tmp).as_posix()}/revision.db",
            demo=False,
            embedded=False,
            keys={
                tokens["author"]: Principal("Orbit", "Author", "developer"),
                tokens["peer"]: Principal("Orbit", "Peer", "developer"),
                tokens["reviewer"]: Principal("Orbit", "Reviewer", "reviewer"),
            },
            provider="openai",
            model="fixture-revision",
            base_url="https://fixture.invalid/v1",
        )
        auth = {"Authorization": "Bearer " + tokens["author"]}
        with TestClient(create_app(cfg), headers=auth) as client:
            data = prepare(client, cfg, tokens)
            with serve(cfg) as url:
                browser(url, out, data, cfg, client.app.state.sessions)
        with TestClient(create_app(cfg), headers=auth) as client:
            check_history(client, data["parent"])
    print(
        "Revision: rejected parent, fresh scope, isolated approval, four diff categories and cold restart passed."
    )


if __name__ == "__main__":
    main()
