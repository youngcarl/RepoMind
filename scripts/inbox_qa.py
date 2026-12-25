"""Two live inboxes over an isolated, older-than-history task and synthetic fixtures."""

import argparse
import io
import json
import os
import secrets
import subprocess
import tempfile
import zipfile
from pathlib import Path

import httpx
from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_PROMPT
from repomind.worker import work_once
from revision_qa import prepare as prepare_remote

NOTE = "退款状态的处理依据是什么？"
ANSWER = "退款沿用收据金额；已在结算用例中验证不再参与优惠。"
PEOPLE = {
    "author": ("Alex", "developer"),
    "peer": ("Taylor · 多门店历史结算与复核工作组", "developer"),
    "reviewer": ("Morgan", "reviewer"),
    "self": ("Morgan", "developer"),
}


def auth(token):
    return {"Authorization": "Bearer " + token}


def open_thread(c, tid, reviewer, note):
    endpoint = f"/api/tasks/{tid}/threads"
    data = c.get(endpoint).raise_for_status().json()
    payload = dict(
        path="shop/pricing.py",
        side="old",
        line=19,
        body=note,
        revision=0,
        patch_sha256=data["patch_sha256"],
    )
    response = c.post(endpoint, headers=auth(reviewer), json=payload)
    return response.raise_for_status().json()["threads"][0]["id"]


def prepare(c, cfg, tokens):
    seed(cfg, c.app.state.sessions)
    (old,) = c.get("/api/tasks").raise_for_status().json()
    oldest = old["id"]
    thread = open_thread(c, oldest, tokens["reviewer"], NOTE)
    fixture = prepare_remote(c, cfg, tokens)
    remote = fixture["parent"]
    c.post(
        f"/api/tasks/{remote}/review",
        headers=auth(tokens["reviewer"]),
        json={"decision": "reject", "comment": "请先处理退款分支。"},
    ).raise_for_status()

    def offline(request):
        raise AssertionError("Demo jobs must not reach a provider")

    def create(key, who="author", *, cancel=False):
        job = c.post(
            "/api/tasks",
            headers={**auth(tokens[who]), "Idempotency-Key": "inbox-" + key},
            json=dict(repo_id=old["repo_id"], prompt=SAMPLE_PROMPT, mode="demo"),
        )
        tid = job.raise_for_status().json()["id"]
        if cancel:
            c.post(
                f"/api/tasks/{tid}/cancel", json={"reason": "未采用的演示草稿"}
            ).raise_for_status()
        else:
            assert work_once(cfg, c.app.state.sessions, httpx.MockTransport(offline))
            assert (
                c.get("/api/tasks/" + tid).raise_for_status().json()["status"] == "pending_review"
            )
        return tid

    peer = create("peer", "peer")
    open_thread(c, peer, tokens["reviewer"], "请说明金额单位。")
    # Same actor as the reviewer but a distinct developer identity: not reviewable.
    own = create("self", "self")
    waiting = create("waiting")
    other = open_thread(c, waiting, tokens["reviewer"], "是否已包含下限测试？")
    threads = f"/api/tasks/{waiting}/threads"
    binding = c.get(threads).raise_for_status().json()
    reply = dict(body="已补充门槛前一分用例。", revision=1, patch_sha256=binding["patch_sha256"])
    c.post(threads + "/" + other + "/reply", json=reply).raise_for_status()
    reviews = [create(f"review-{i:02}") for i in range(12)]
    # Actual API transitions, rather than fabricated SQL timestamps or a mocked list.
    for i in range(101):
        create(f"archive-{i:03}", cancel=True)
    recent = c.get("/api/tasks").raise_for_status().json()
    assert len(recent) == 100 and all(t["status"] == "cancelled" for t in recent)
    # Push both real target snapshots beyond the independent repository list cap.
    for i in range(101):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("build.py", f"BUILD_NUMBER = {i}\n")
        upload = c.post("/api/repos", files={"file": (f"release-{i:03}.zip", stream.getvalue())})
        upload.raise_for_status()
    catalog = c.get("/api/repos").raise_for_status().json()
    remote_repo = fixture["query"]["repo_id"]
    assert len(catalog) == 100
    assert {old["repo_id"], remote_repo}.isdisjoint(r["id"] for r in catalog)
    return dict(
        tokens=tokens,
        repo=old["repo_id"],
        oldest=oldest,
        thread=thread,
        newest=catalog[0]["id"],
        remote_repo=remote_repo,
        remote=remote,
        peer=peer,
        own=own,
        waiting=waiting,
        reviews=reviews,
        note=NOTE,
        answer=ANSWER,
    )


def check(c, data, *, resolved):
    def inbox(who, **params):
        response = c.get(
            "/api/inbox", headers=auth(data["tokens"][who]), params={"limit": 50, **params}
        )
        return response.raise_for_status().json()

    author = inbox("author")
    reviewer = inbox("reviewer")
    assert author["counts"] == dict(review=0, resolve=0, reply=int(not resolved), revise=1)
    assert reviewer["counts"] == dict(review=12 + int(resolved), resolve=1, reply=0, revise=0)
    expected = [] if resolved else [data["oldest"]]
    assert [row["task_id"] for row in author["items"]] == expected + [data["remote"]]
    assert [row["task_id"] for row in inbox("peer")["items"]] == [data["peer"]]
    assert [row["task_id"] for row in inbox("author", repo_id=data["repo"])["items"]] == expected
    others = [data["waiting"], *data["reviews"]]
    if resolved:
        others.insert(0, data["oldest"])
    assert [row["task_id"] for row in reviewer["items"]] == others
    assert all(row["task_id"] != data["own"] for row in reviewer["items"])
    assert all(NOTE not in json.dumps(page, ensure_ascii=False) for page in [author, reviewer])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/inbox-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tokens = {name: secrets.token_hex(24) for name in PEOPLE}
        cfg = Config(
            database=f"sqlite:///{Path(tmp).as_posix()}/inbox.db",
            demo=False,
            embedded=False,
            keys={
                tokens[key]: Principal("Studio", actor, role)
                for key, (actor, role) in PEOPLE.items()
            },
            provider="openai",
            model="fixture-inbox",
            base_url="https://fixture.invalid/v1",
        )
        with TestClient(create_app(cfg), headers=auth(tokens["author"])) as client:
            data = prepare(client, cfg, tokens)
            check(client, data, resolved=False)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/inbox.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(data).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        with TestClient(create_app(cfg), headers=auth(tokens["author"])) as client:
            check(client, data, resolved=True)
            path = f"/api/tasks/{data['oldest']}/threads"
            (item,) = client.get(path).raise_for_status().json()["threads"]
            assert item["resolved_by"] == "Morgan" and item["messages"][1]["body"] == ANSWER
    print(
        "Inbox: old-task reply and resolution, identity, snapshot filter, pagination and cold restart passed."
    )


if __name__ == "__main__":
    main()
