"""A valid task must keep the same authorization through approval and export."""

import hashlib
import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sandbox import validate_edits
from repomind.store import RouteBinding, Task, TaskPins, TaskScope
from repomind.worker import work_once
from sqlalchemy import event, select

AUTHOR = "A" * 32
REVIEWER = {"Authorization": "Bearer " + "B" * 32}
APPROVE = {"decision": "approve", "comment": "按批准的范围复核测试变更。"}
HIDDEN = "archive/legacy.py"
FILES = {
    "stock.py": "def remaining(stock, held):\n    return stock - held\n",
    HIDDEN: "def old_rule():\n    return 1\n",
}
PROMPT = "修正库存剩余量，预留过多时库存不得为负数。"
KEY = {"Idempotency-Key": "context-audit"}
POST = "/api/tasks"
PREVIEW = "/api/context/preview"


def upload(c, files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return (
        c.post("/api/repos", files={"file": ("store.zip", buf.getvalue())})
        .raise_for_status()
        .json()
    )


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not os.getenv("REPOMIND_TEST_PG"), reason="uses disposable PostgreSQL"
            ),
        ),
    ]
)
def lab(tmp_path, request):
    database = f"sqlite:///{tmp_path}/test.db"
    if request.param == "postgres":
        database = os.environ["REPOMIND_TEST_PG"]
        assert database.startswith("postgresql+psycopg://")
    workspace = "scope-" + uuid4().hex
    cfg = Config(
        database=database,
        demo=False,
        embedded=False,
        provider="openai",
        model="mock",
        base_url="https://fixture.invalid/v1",
        key="fixture",
        keys={
            AUTHOR: Principal(workspace, "Dev", "developer"),
            "B" * 32: Principal(workspace, "Lead", "reviewer"),
        },
    )
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + AUTHOR}) as c:
        repo = upload(c, FILES)
        query = dict(repo_id=repo["id"], prompt=PROMPT, excluded_paths=[HIDDEN])
        preview = c.post(PREVIEW, json=query).raise_for_status().json()
        data = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
        yield SimpleNamespace(
            client=c, cfg=cfg, repo=repo, preview=preview, body=data, sessions=c.app.state.sessions
        )
        for task in c.get(POST).json():
            if task["status"] in ("queued", "running"):
                c.post(f"{POST}/{task['id']}/cancel").raise_for_status()


def complete(lab):
    task = lab.client.post(POST, json=lab.body, headers=KEY).raise_for_status().json()
    messages = iter(
        [
            {"paths": ["stock.py"], "plan": ["核对预留量", "修改返回值"]},
            {
                "summary": "限制最小剩余库存",
                "edits": [
                    {
                        "path": "stock.py",
                        "before": "return stock - held",
                        "after": "return max(0, stock - held)",
                    }
                ],
            },
        ]
    )

    def adapter(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(next(messages))}}]}
        )

    assert work_once(lab.cfg, lab.sessions, httpx.MockTransport(adapter))
    url = POST + "/" + task["id"]
    assert lab.client.get(url).json()["status"] == "pending_review"
    return url, task["id"]


def test_approved_receipt_is_reproducible_and_does_not_copy_evidence(lab):
    c = lab.client
    url, _ = complete(lab)
    review = c.post(url + "/review", headers=REVIEWER, json=APPROVE).raise_for_status().json()
    assert review["context_digest"] == lab.preview["digest"]
    bundle = c.get(url + "/handoff").raise_for_status().content
    with zipfile.ZipFile(io.BytesIO(bundle)) as z:
        manifest = json.loads(z.read("verification.json"))
        receipt = manifest["context"]
        assert receipt == {
            k: lab.preview[k]
            for k in (
                "digest",
                "revision",
                "provider",
                "model",
                "file_count",
                "excluded_paths",
                "inventory",
                "limits",
            )
        }
        assert "evidence" not in receipt and lab.cfg.base_url not in str(receipt)
        assert receipt["digest"] in z.read("PR.md").decode("utf8")
        assert z.read("source/" + HIDDEN) == FILES[HIDDEN].encode()
        assert HIDDEN not in z.read("change.patch").decode()
    # The stored route and author, not the current reviewer or model, bind a historic receipt.
    with TestClient(
        create_app(replace(lab.cfg, provider="off", base_url="", model="")), headers=REVIEWER
    ) as old:
        assert old.get(url + "/context").json() == lab.preview
        assert old.get(url + "/handoff").content == bundle


@pytest.mark.parametrize("stage", ["review", "export"])
def test_modified_patch_cannot_be_approved_or_exported_outside_receipt(lab, stage):
    url, tid = complete(lab)
    c = lab.client
    if stage == "export":
        c.post(url + "/review", headers=REVIEWER, json=APPROVE).raise_for_status()
    _, different = validate_edits(
        FILES, [{"path": HIDDEN, "before": "return 1", "after": "return 2"}]
    )
    with lab.sessions.begin() as db:
        db.get(Task, tid).diff = different
    if stage == "review":
        assert c.post(url + "/review", headers=REVIEWER, json=APPROVE).status_code == 409
        assert c.get(url).json()["status"] == "pending_review"
        assert (
            c.post(
                url + "/review", headers=REVIEWER, json=dict(APPROVE, decision="reject")
            ).status_code
            == 200
        )
    assert c.get(url + "/handoff").status_code == 409
    assert c.get(url + "/patch").status_code == 409


@pytest.mark.parametrize("pinned", [False, True])
def test_blind_key_replay_cannot_change_approved_scope(lab, pinned):
    c = lab.client
    change = {"pinned_paths": ["stock.py"]} if pinned else {"excluded_paths": []}
    query = dict(repo_id=lab.repo["id"], prompt=PROMPT, excluded_paths=[HIDDEN])
    digest = c.post(PREVIEW, json={**query, **change}).raise_for_status().json()["digest"]
    alternate = dict(lab.body, context_digest=digest, **change)

    def create(i):
        body = lab.body if i % 2 else alternate
        return c.post(POST, headers=KEY, json=body)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(create, range(6)))
    assert sorted(r.status_code for r in results) == [202] * 3 + [409] * 3
    (winner,) = c.get(POST).json()
    receipt = c.get(POST + "/" + winner["id"] + "/context").raise_for_status().json()
    assert winner["context_digest"] == receipt["digest"]
    for i, r in enumerate(results):
        intended = lab.body if i % 2 else alternate
        assert (r.status_code == 202) == (receipt["digest"] == intended["context_digest"])
    with lab.sessions() as db:
        ids = db.scalars(
            select(TaskScope.task_id)
            .join(Task, Task.id == TaskScope.task_id)
            .where(Task.workspace == lab.cfg.keys[AUTHOR].workspace)
        ).all()
        assert ids == [winner["id"]]
        pin_rows = db.scalars(
            select(TaskPins)
            .join(Task, Task.id == TaskPins.task_id)
            .where(Task.workspace == lab.cfg.keys[AUTHOR].workspace)
        ).all()
        if pins := receipt.get("pinned_paths"):
            (row,) = pin_rows
            assert row.pinned_paths == pins and row.task_id == winner["id"]
        else:
            assert not pin_rows


def test_legacy_row_without_scope_cannot_be_reused_or_retried(lab):
    c = lab.client
    task = c.post(POST, json=lab.body, headers=KEY).raise_for_status().json()
    with lab.sessions.begin() as db:
        db.delete(db.get(TaskScope, task["id"]))
    url = POST + "/" + task["id"]
    assert c.get(url + "/context").status_code == 409
    assert c.post(POST, json=lab.body, headers=KEY).status_code == 409
    c.post(url + "/cancel").raise_for_status()
    retry = c.post(
        url + "/retry", json={"confirm_remote": True}, headers={"Idempotency-Key": "new-attempt"}
    )
    assert retry.status_code == 409
    assert len(c.get(POST).json()) == 1


def test_worker_protocol_fences_legacy_versions_and_skips_global_index(lab):
    cfg = lab.cfg
    engine = lab.sessions.kw["bind"]
    statements = []

    def observe(conn, cursor, stmt, params, context, many):
        if "FROM repositories" in stmt:
            statements.append(stmt)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        _, tid = complete(lab)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert statements and all("repositories.graph" not in stmt for stmt in statements)
    legacy = hashlib.sha256(
        json.dumps([cfg.provider, cfg.base_url, cfg.model]).encode()
    ).hexdigest()
    with lab.sessions() as db:
        route = db.get(RouteBinding, tid)
        assert legacy != route.route_id == cfg.route_id
    # Rotating a credential at the same endpoint must not change the agreed destination.
    assert replace(cfg, key="updated-fixture").route_id == cfg.route_id


def test_large_valid_file_picker_and_bounded_json(lab):
    c = lab.client
    files = {f"archive/{n:03}-" + "a" * 90 + ".py": "count = 1\n" for n in range(198)}
    files["stock.py"] = FILES["stock.py"]
    repo = upload(c, files)
    excluded = sorted(set(files) - {"stock.py"})
    query = dict(repo_id=repo["id"], prompt=PROMPT, excluded_paths=excluded)
    assert len(json.dumps(query)) > 16384
    preview = c.post(PREVIEW, json=query).raise_for_status().json()
    assert preview["inventory"] == ["stock.py"]
    data = dict(query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
    task = c.post(POST, headers=KEY, json=data).raise_for_status().json()
    assert c.get(POST + "/" + task["id"] + "/context").json() == preview
    for path in (POST, PREVIEW):
        assert c.post(path, json={"x": "a" * (1024 * 1024)}, headers=KEY).status_code == 413
