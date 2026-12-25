"""HTTP + real database races. Never drain the global queue or execute a repository."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, Event

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT
from repomind.store import LeaseLost, Repo, Task, Trace, append, record, uid
from sqlalchemy import select, update

_PARTIES = 6
_BACKENDS = [
    "sqlite",
    pytest.param(
        "postgres",
        marks=pytest.mark.skipif(
            not os.getenv("REPOMIND_TEST_PG"),
            reason="set REPOMIND_TEST_PG to disposable PostgreSQL",
        ),
    ),
]


def race(*operations):
    """Make every contender ready before releasing any; do not infer order from sleeps."""
    gate = Barrier(len(operations), timeout=20)

    def run(operation):
        gate.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(run, operation) for operation in operations]
        return [future.result(timeout=45) for future in futures]


@dataclass
class Workspace:
    client: TestClient
    workspace: str
    repo_id: str
    credentials: dict[str, str]

    @property
    def sessions(self):
        return self.client.app.state.sessions

    def auth(self, who="owner"):
        if who == "anonymous":
            return {}
        return {"Authorization": f"Bearer {self.credentials[who]}"}

    def submit(self):
        response = self.client.post(
            "/api/tasks",
            headers={**self.auth(), "Idempotency-Key": uid()},
            json={"repo_id": self.repo_id, "mode": "demo", "prompt": SAMPLE_PROMPT},
        )
        assert response.status_code == 202, response.text
        return response.json()["id"]

    def start(self, task_id):
        # take_job() is intentionally global: don't let an unrelated pending job
        # in a shared disposable database become this test's worker fixture.
        token = uid()
        with self.sessions.begin() as db:
            task = db.scalar(
                update(Task)
                .where(
                    Task.id == task_id, Task.workspace == self.workspace, Task.status == "queued"
                )
                .values(status="running", lease=token, lease_until=time.time() + 600)
                .returning(Task)
            )
            assert task is not None
            append(db, task, "started", "Test worker acquired a scoped lease")
        return token

    def cancel(self, task_id, who="owner"):
        return self.client.post(
            f"/api/tasks/{task_id}/cancel",
            headers=self.auth(who),
            json={"reason": "暂停执行，重新核对任务范围"},
        )

    def retry(self, task_id, key, who="owner"):
        headers = self.auth(who)
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.client.post(
            f"/api/tasks/{task_id}/retry", headers=headers, json={"confirm_remote": False}
        )

    def get(self, task_id):
        response = self.client.get(f"/api/tasks/{task_id}", headers=self.auth())
        assert response.status_code == 200, response.text
        return response.json()

    def trace(self, task_id):
        # Check persisted sequence against the API, not only against API row counts.
        response = self.client.get(f"/api/tasks/{task_id}/events", headers=self.auth())
        assert response.status_code == 200
        with self.sessions() as db:
            task = db.get(Task, task_id)
            rows = db.scalars(select(Trace).where(Trace.task_id == task_id).order_by(Trace.seq))
            events = [row.public() for row in rows]
            assert [row["seq"] for row in events] == list(range(1, task.seq + 1))
            assert events == response.json()
            if task.status != "running":
                assert task.lease is None
        return [row["kind"] for row in events]

    def all_ids(self):
        with self.sessions() as db:
            return set(db.scalars(select(Task.id).where(Task.workspace == self.workspace)))


@pytest.fixture(params=_BACKENDS)
def ws(request, tmp_path):
    if request.param == "postgres":
        url = os.environ["REPOMIND_TEST_PG"]
        assert url.startswith("postgresql+psycopg://")
    else:
        url = f"sqlite:///{tmp_path}/races.db"
    tenant = "lifecycle-" + uid()
    principals = {
        "owner": Principal(tenant, "author", "developer"),
        "peer": Principal(tenant, "peer", "developer"),
        "reviewer": Principal(tenant, "reviewer", "reviewer"),
        "foreign": Principal(tenant + "-foreign", "author", "developer"),
    }
    credentials = {name: uid() for name in principals}
    cfg = Config(
        database=url,
        demo=False,
        embedded=False,
        keys={credentials[name]: principal for name, principal in principals.items()},
    )
    with TestClient(create_app(cfg)) as client:
        workspace = Workspace(client, tenant, uid(), credentials)
        with workspace.sessions.begin() as db:
            db.add(
                Repo(
                    id=workspace.repo_id,
                    name="race-fixture",
                    workspace=tenant,
                    sample=True,
                    revision=uid(),
                    files=SAMPLE_FILES,
                    graph=build_index(SAMPLE_FILES),
                )
            )
        try:
            yield workspace
        finally:
            # Fence only this test's outstanding jobs even if an assertion failed.
            # Preserve all history: no global worker, TRUNCATE, DELETE or schema drop.
            with workspace.sessions.begin() as db:
                remaining = db.scalars(
                    update(Task)
                    .where(
                        Task.workspace.in_([tenant, tenant + "-foreign"]),
                        Task.status.in_(["queued", "running"]),
                    )
                    .values(status="failed", lease=None, lease_until=0, error="Fixture teardown")
                    .returning(Task)
                ).all()
                for task in remaining:
                    append(db, task, "failed", "Fixture teardown")


@pytest.mark.parametrize("running", [False, True], ids=["queued", "running"])
def test_cancel_storm_revokes_writes_exactly_once(ws, running):
    task_id = ws.submit()
    token = ws.start(task_id) if running else None
    responses = race(*([lambda: ws.cancel(task_id)] * _PARTIES))
    assert [r.status_code for r in responses] == [200] * _PARTIES
    assert {r.json()["status"] for r in responses} == {"cancelled"}
    terminal = ws.get(task_id)
    assert terminal["status"] == "cancelled"
    assert ws.cancel(task_id).status_code == 200
    if token:
        with pytest.raises(LeaseLost):
            record(ws.sessions, task_id, token, "late", "late event", summary="must not persist")
    assert ws.get(task_id) == terminal
    kinds = ws.trace(task_id)
    assert kinds[-1] == "cancelled" and kinds.count("cancelled") == 1
    assert "late" not in kinds


@pytest.mark.parametrize("initial", ["failed", "cancelled"])
@pytest.mark.parametrize("same_key", [True, False], ids=["same-key", "distinct-keys"])
def test_retry_contention_creates_exactly_one_successor(ws, initial, same_key):
    parent = ws.submit()
    if initial == "failed":
        record(
            ws.sessions,
            parent,
            ws.start(parent),
            "failed",
            "fixture failure",
            status="failed",
            error="not inherited",
            summary="previous attempt",
        )
    else:
        assert ws.cancel(parent).status_code == 200
    keys = [uid()] * _PARTIES if same_key else [uid() for _ in range(_PARTIES)]
    replies = race(*(lambda k=k: ws.retry(parent, k) for k in keys))
    expected = [202] * _PARTIES if same_key else [202] + [409] * (_PARTIES - 1)
    assert sorted(r.status_code for r in replies) == expected
    winners = [(k, r.json()) for k, r in zip(keys, replies) if r.status_code == 202]
    winner_key, first = winners[0]
    child = first["id"]
    assert child != parent and all(row["id"] == child for _, row in winners)
    assert all(row["retry_of"] == parent for _, row in winners)
    attempt = ws.get(child)
    previous = ws.get(parent)
    assert previous["status"] == initial
    assert previous["retry_id"] == child and attempt["retry_of"] == parent
    assert attempt["status"] == "queued" and attempt["error"] is None
    assert attempt["summary"] == "" and attempt["diff"] == ""
    for field in ("mode", "repo_id", "requested_by", "prompt"):
        assert attempt[field] == previous[field]
    replay = ws.retry(parent, winner_key)
    assert replay.status_code == 202 and replay.json()["id"] == child
    assert ws.retry(parent, uid()).status_code == 409
    assert ws.all_ids() == {parent, child}
    assert ws.trace(parent).count(initial) == 1
    assert ws.trace(child).count("queued") == 1
    assert ws.cancel(child).status_code == 200


@pytest.mark.parametrize(
    "first", [None, "worker", "cancel"], ids=["race", "worker-first", "cancel-first"]
)
def test_worker_final_commit_and_cancel_are_mutually_exclusive(ws, first):
    task_id = ws.submit()
    token = ws.start(task_id)
    committed = Event()

    def ordered(side, fn):
        # Cover both serializations deterministically in addition to a free race.
        if first and first != side:
            assert committed.wait(timeout=30)
        try:
            return fn()
        finally:
            if first == side:
                committed.set()

    def complete():
        try:
            record(
                ws.sessions,
                task_id,
                token,
                "ready",
                "worker committed",
                status="pending_review",
                summary="ready",
                diff="fixture patch",
            )
        except LeaseLost:
            return "fenced"
        return "committed"

    outcome, response = race(
        lambda: ordered("worker", complete),
        lambda: ordered("cancel", lambda: ws.cancel(task_id)),
    )
    row = ws.get(task_id)
    kinds = ws.trace(task_id)
    if outcome == "committed":
        assert first != "cancel" and response.status_code == 409
        assert row["status"] == "pending_review" and row["diff"] == "fixture patch"
        assert kinds[-1] == "ready" and kinds.count("ready") == 1 and "cancelled" not in kinds
    else:
        assert first != "worker" and response.status_code == 200
        assert row["status"] == "cancelled" and not row["diff"] and not row["summary"]
        assert kinds[-1] == "cancelled" and kinds.count("cancelled") == 1 and "ready" not in kinds
    with pytest.raises(LeaseLost):
        record(ws.sessions, task_id, token, "failed", "too late", status="failed")
    assert ws.get(task_id) == row and ws.trace(task_id) == kinds


def test_only_authenticated_owner_may_cancel_retry_or_replay(ws):
    task_id = ws.submit()
    key = uid()
    denied = {"anonymous": 401, "reviewer": 403, "peer": 403, "foreign": 404}
    for who, status in denied.items():
        assert ws.cancel(task_id, who).status_code == status
    assert ws.get(task_id)["status"] == "queued"
    assert ws.retry(task_id, key).status_code == 409
    assert ws.cancel(task_id).status_code == 200
    assert ws.retry(task_id, None).status_code == 422
    for who, status in denied.items():
        assert ws.retry(task_id, key, who).status_code == status
    assert ws.all_ids() == {task_id}
    created = ws.retry(task_id, key)
    assert created.status_code == 202
    child = created.json()["id"]
    for who, status in denied.items():
        assert ws.retry(task_id, key, who).status_code == status
        assert ws.cancel(task_id, who).status_code == status
    assert ws.all_ids() == {task_id, child}
    assert ws.cancel(child).status_code == 200
