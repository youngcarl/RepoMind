"""Revision admission: real rejected remote attempts, atomic branching, isolated queues."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from threading import Barrier

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import quota, store
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.snapshots import digest
from repomind.store import (
    EvidenceReceipt,
    Repo,
    RouteBinding,
    Task,
    TaskCallLimit,
    TaskPins,
    TaskRetry,
    TaskScope,
    Trace,
    append,
    uid,
)
from repomind.worker import work_once
from sqlalchemy import event, select, update
from sqlalchemy.orm import sessionmaker, with_loader_criteria

_AUTHOR, _PEER, _REVIEWER, _OTHER = ("a" * 32, "p" * 32, "r" * 32, "z" * 32)
_TASKS = "/api/tasks"
_FILES = {
    "stock.py": "def remaining(stock, held):\n    return stock - held\n",
    "policy.py": "def floor(value):\n    return max(0, value)\n",
    "archive.py": "def archived():\n    return True\n",
}
_PLAN = {"paths": ["stock.py"], "plan": ["分析预留库存", "调整扣减公式"]}
_EDIT = {
    "summary": "库存最小值为零",
    "edits": [
        {
            "path": "stock.py",
            "before": "return stock - held",
            "after": "return max(0, stock - held)",
        }
    ],
}


def auth(token=_AUTHOR, key=None):
    result = {"Authorization": "Bearer " + token}
    if key:
        result["Idempotency-Key"] = key
    return result


def ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def race(*operations):
    gate = Barrier(len(operations), timeout=25)

    def run(operation):
        gate.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(run, op) for op in operations]
        return [f.result(timeout=50) for f in futures]


@dataclass
class Parent:
    task: dict
    events: list
    context: dict
    seal: str

    @property
    def tid(self):
        return self.task["id"]


@dataclass
class Lab:
    client: TestClient
    cfg: Config
    tenant: str
    repo: str
    sessions: sessionmaker

    def get(self, path):
        return ok(self.client.get(path, headers=auth()))

    def request(self, prompt, pins, actor=_AUTHOR):
        query = dict(
            repo_id=self.repo, prompt=prompt, excluded_paths=["archive.py"], pinned_paths=pins
        )
        preview = ok(self.client.post("/api/context/preview", json=query, headers=auth(actor)))
        return dict(query, mode="remote", confirm_remote=True, context_digest=preview["digest"])

    def reject(self, suffix="one"):
        body = self.request(f"修正 stock.remaining 的库存扣减下限，批次 {suffix}。", [])
        task = ok(self.client.post(_TASKS, headers=auth(key="parent-" + suffix), json=body), 202)
        url = f"{_TASKS}/{task['id']}"
        replies = iter([_PLAN, _EDIT])

        def answer(request):
            message = {"content": json.dumps(next(replies))}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        worker = replace(self.cfg, keys={}, key="fixture-only")
        assert work_once(worker, self.sessions, httpx.MockTransport(answer))
        candidate = self.get(url)
        assert candidate["status"] == "pending_review" and candidate["usage"]["calls"] == 2
        review = {"decision": "reject", "comment": f"请补充边界测试。意见 {suffix}"}
        rejected = ok(self.client.post(url + "/review", headers=auth(_REVIEWER), json=review))
        assert rejected["status"] == "rejected" and len(rejected["rejection_digest"]) == 64
        assert rejected == self.get(url) and "revision_id" not in rejected
        with self.sessions() as db:
            seal = db.get(EvidenceReceipt, task["id"]).seal
        return Parent(rejected, self.get(url + "/events"), self.get(url + "/context"), seal)

    def revision(self, parent, suffix="标准", actor=_AUTHOR):
        body = self.request(
            f"修正 stock.remaining 的库存下限并增加边界测试，方案 {suffix}。", ["policy.py"], actor
        )
        return dict(body, rejection_digest=parent.task["rejection_digest"])

    def revise(self, parent, body, key, actor=_AUTHOR):
        return self.client.post(
            f"{_TASKS}/{parent.tid}/revise", headers=auth(actor, key), json=body
        )

    def audit(self, *branches, ordinary=None):
        """No lost parent audit history, abandoned attempt, side branch or extra call."""
        ids = {parent.tid for parent, _ in branches}
        ids.update(child["id"] for _, child in branches if child)
        if ordinary:
            ids.add(ordinary["id"])
        views = {row["id"]: row for row in self.get(_TASKS)}
        assert views.keys() == ids
        assert self.get("/api/quota")["used"] == len(branches) * 2
        with self.sessions() as db:
            assert set(db.scalars(select(Task.id).where(Task.workspace == self.tenant))) == ids
            links = db.scalars(
                select(store.TaskRevision).where(store.TaskRevision.parent_id.in_(ids))
            )
            assert {
                e.parent_id: (e.child_id, e.rejection_digest, e.base_revision, e.child_scope)
                for e in links
            } == {
                p.tid: (c["id"], p.task["rejection_digest"], digest(_FILES), c["context_digest"])
                for p, c in branches
                if c
            }
            assert not db.scalar(select(TaskRetry.parent_id).where(TaskRetry.parent_id.in_(ids)))
            for parent, child in branches:
                url = f"{_TASKS}/{parent.tid}"
                expected = dict(parent.task)
                if child:
                    expected["revision_id"] = child["id"]
                assert self.get(url) == views[parent.tid] == expected
                assert self.get(url + "/context") == parent.context
                assert self.get(url + "/events") == parent.events
                assert db.get(EvidenceReceipt, parent.tid).seal == parent.seal
                if not child:
                    continue
                cid = child["id"]
                assert views[cid] == child == self.get(f"{_TASKS}/{cid}")
                assert child["revision_of"] == parent.tid and "revision_id" not in child
                assert child["status"] in ("queued", "cancelled") and child["usage"]["calls"] == 0
                assert child["retry_of"] is None and child["repo_id"] == self.repo
                assert child["context_digest"] != parent.task["context_digest"]
                assert child["prompt"] != parent.task["prompt"]
                assert not child["diff"] and child["review"] is None
                context = self.get(f"{_TASKS}/{cid}/context")
                assert context["digest"] == db.get(TaskScope, cid).digest == child["context_digest"]
                assert (
                    context["pinned_paths"] == db.get(TaskPins, cid).pinned_paths == ["policy.py"]
                )
                assert db.get(RouteBinding, cid).route_id == self.cfg.route_id
                assert db.get(TaskCallLimit, cid).ceiling == self.cfg.daily_call_limit
                assert db.get(EvidenceReceipt, cid) is None
                events = self.get(f"{_TASKS}/{cid}/events")
                history = [(1, "queued")]
                if child["status"] == "cancelled":
                    history.append((2, "cancelled"))
                assert [(e["seq"], e["kind"]) for e in events] == history


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not os.getenv("REPOMIND_TEST_PG"),
                reason="set REPOMIND_TEST_PG to disposable PostgreSQL",
            ),
        ),
    ]
)
def lab(request, tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("external transport invoked")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(quota, "now_utc", lambda: datetime(2026, 12, 19, 12, tzinfo=UTC))
    database = f"sqlite:///{tmp_path}/revisions.db"
    if request.param == "postgres":
        database = os.environ["REPOMIND_TEST_PG"]
        assert database.startswith("postgresql+psycopg://")
    tenant, rid = "revision-" + uid(), uid()
    cfg = Config(
        database=database,
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid/v1",
        daily_call_limit=30,
        keys={
            _AUTHOR: Principal(tenant, "Alice", "developer"),
            _PEER: Principal(tenant, "Bob", "developer"),
            _REVIEWER: Principal(tenant, "Cora", "reviewer"),
            _OTHER: Principal(tenant + "-other", "Alice", "developer"),
        },
    )
    with TestClient(create_app(cfg)) as client:
        with client.app.state.sessions() as db:
            sessions = sessionmaker(db.get_bind(), expire_on_commit=False)

        @event.listens_for(sessions, "do_orm_execute")
        def scope_claim(state):
            # Keep even earlier jobs from unrelated tests out of this worker's global queue.
            if state.is_select:
                state.statement = state.statement.options(
                    with_loader_criteria(Task, Task.workspace == tenant)
                )

        with sessions.begin() as db:
            db.add(
                Repo(
                    id=rid,
                    workspace=tenant,
                    name="revision-fixture",
                    files=_FILES,
                    revision=digest(_FILES),
                    graph=build_index(_FILES),
                    sample=False,
                )
            )
        try:
            yield Lab(client, cfg, tenant, rid, sessions)
        finally:
            with sessions.begin() as db:
                jobs = db.scalars(
                    update(Task)
                    .where(Task.workspace == tenant, Task.status.in_(("queued", "running")))
                    .values(status="failed", lease=None, lease_until=0, error="Fixture teardown")
                    .returning(Task)
                )
                for job in jobs:
                    append(db, job, "failed", "Fixture teardown")


@pytest.mark.parametrize("same_key", [True, False], ids=["same-key", "different-keys"])
def test_six_requests_one_revision_branch_and_idempotent_winner(lab, same_key):
    parent = lab.reject()
    body = lab.revision(parent)
    keys = ["revision-shared" if same_key else f"revision-{i}" for i in range(6)]
    requests = [partial(lab.revise, parent, body, key) for key in keys]
    responses = race(*requests)
    statuses = [r.status_code for r in responses]
    assert sorted(statuses) == ([202] * 6 if same_key else [202] + [409] * 5)
    winner = responses[statuses.index(202)].json()
    assert all(r.json() == winner for r in responses if r.status_code == 202)
    replays = race(*requests)
    assert [r.status_code for r in replays] == statuses
    assert all(r.json() == winner for r in replays if r.status_code == 202)
    lab.audit((parent, winner))


def test_two_valid_previews_racing_one_key_do_not_mix_prompts_and_receipts(lab):
    parent = lab.reject()
    options = [lab.revision(parent, "甲"), lab.revision(parent, "乙")]
    responses = race(*(partial(lab.revise, parent, body, "preview-key") for body in options * 3))
    assert sorted(r.status_code for r in responses) == [202] * 3 + [409] * 3
    winner = next(r.json() for r in responses if r.status_code == 202)
    for request, response in zip(options * 3, responses, strict=True):
        matched = request["context_digest"] == winner["context_digest"]
        assert matched == (request["prompt"] == winner["prompt"]) == (response.status_code == 202)
    lab.audit((parent, winner))


def test_cross_workspace_and_non_author_cannot_borrow_a_winning_key(lab):
    parent = lab.reject()
    body = lab.revision(parent)
    peer = lab.revision(parent, actor=_PEER)
    assert lab.revise(parent, body, None).status_code == 422
    key = "private-operation"
    operations = [
        partial(lab.revise, parent, body, key, _OTHER),
        partial(lab.revise, parent, peer, key, _PEER),
        partial(lab.revise, parent, body, key, _REVIEWER),
        partial(lab.revise, parent, dict(body, rejection_digest="0" * 64), key),
        partial(lab.revise, parent, body, key),
    ]
    for _ in range(2):
        results = race(*operations)
        assert [r.status_code for r in results] == [404, 403, 403, 409, 202]
        child = results[-1].json()
        assert all(child["id"] not in r.text for r in results[:-1])
    lab.audit((parent, child))


def test_identical_new_request_cannot_be_linked_to_two_different_rejections(lab):
    parents = [lab.reject("left"), lab.reject("right")]
    bodies = [lab.revision(parent) for parent in parents]
    assert bodies[0]["context_digest"] == bodies[1]["context_digest"]
    assert bodies[0]["rejection_digest"] != bodies[1]["rejection_digest"]
    responses = race(
        *(partial(lab.revise, p, b, "two-parents") for p, b in zip(parents, bodies, strict=True))
    )
    statuses = [r.status_code for r in responses]
    assert sorted(statuses) == [202, 409]
    winner = statuses.index(202)
    other = 1 - winner
    child = responses[winner].json()
    lab.audit((parents[winner], child), (parents[other], None))
    independent = ok(lab.revise(parents[other], bodies[other], "other-branch"), 202)
    assert independent["id"] != child["id"]
    lab.audit((parents[winner], child), (parents[other], independent))


def test_revision_and_unrelated_new_task_cannot_share_an_idempotency_key(lab):
    parent = lab.reject()
    body = lab.revision(parent)
    standalone = {k: v for k, v in body.items() if k != "rejection_digest"}
    key = "operation-kind"
    revise = partial(lab.revise, parent, body, key)
    create = partial(lab.client.post, _TASKS, headers=auth(key=key), json=standalone)
    a, b = race(revise, create)
    assert sorted([a.status_code, b.status_code]) == [202, 409]
    assert [r.status_code for r in race(revise, create)] == [a.status_code, b.status_code]
    if a.status_code == 202:
        lab.audit((parent, a.json()))
    else:
        assert "revision_of" not in b.json()
        lab.audit((parent, None), ordinary=b.json())


def test_concurrent_replays_cannot_requeue_a_cancelled_revision(lab):
    parent = lab.reject()
    body = lab.revision(parent)
    replay = partial(lab.revise, parent, body, "cancel-vs-replay")
    issued = ok(replay(), 202)
    cancel = partial(lab.client.post, f"{_TASKS}/{issued['id']}/cancel", headers=auth())
    cancellation, *results = race(cancel, *([replay] * 5))
    cancelled = ok(cancellation)
    assert cancelled["status"] == "cancelled" and cancelled["id"] == issued["id"]
    # Both serializations are allowed. No replay may mix fields from the two states.
    for response in results:
        assert ok(response, 202) in (issued, cancelled)
    assert ok(replay(), 202) == cancelled
    assert lab.revise(parent, body, "other-after-cancel").status_code == 409
    lab.audit((parent, cancelled))


@pytest.mark.parametrize(
    "failure_table", [store.TaskRevision, Trace], ids=["after-link", "after-queued-event"]
)
def test_inserted_revision_link_and_new_attempt_roll_back_together(lab, failure_table):
    parent = lab.reject()
    body = lab.revision(parent)
    key = "rollback-revision"
    with lab.sessions() as db:
        engine = db.get_bind()
    inserted = []

    def interrupt(conn, cursor, sql, params, context, many):
        if not context.isinsert:
            return
        table = context.compiled.statement.table.name
        if table == store.TaskRevision.__tablename__:
            inserted.append(context.compiled_parameters[0]["child_id"])
        if table == failure_table.__tablename__:
            raise RuntimeError("synthetic revision interruption")

    event.listen(engine, "after_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="synthetic revision interruption"):
            lab.revise(parent, body, key)
    finally:
        event.remove(engine, "after_cursor_execute", interrupt)
    (cid,) = inserted
    lab.audit((parent, None))
    with lab.sessions() as db:
        for model in (Task, TaskScope, RouteBinding, TaskCallLimit, TaskPins, EvidenceReceipt):
            assert db.get(model, cid) is None
        assert not db.scalar(select(Trace.task_id).where(Trace.task_id == cid))
    child = ok(lab.revise(parent, body, key), 202)
    lab.audit((parent, child))
