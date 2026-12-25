"""Concurrent quota enforcement through the real API, worker, transactions and HTTP adapter."""

from __future__ import annotations

import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from threading import Barrier, Event, Lock

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import quota, worker
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.snapshots import digest
from repomind.store import DailyCalls, EvidenceReceipt, Repo, Task, Trace, append, uid
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import sessionmaker, with_loader_criteria

_NOW = datetime(2026, 5, 19, 13, 20, tzinfo=UTC)
_FILES = {"stock.py": "def remaining(stock, held):\n    return stock - held\n"}
_PLAN = {"paths": ["stock.py"], "plan": ["核对预留库存", "修正最低值"]}
_EDIT = {
    "summary": "库存不得为负",
    "edits": [
        {
            "path": "stock.py",
            "before": "return stock - held",
            "after": "return max(0, stock - held)",
        }
    ],
}
_TASKS = "/api/tasks"


def ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def model_events(db, tid):
    return db.scalar(
        select(func.count()).select_from(Trace).where(Trace.task_id == tid, Trace.kind == "model")
    )


@dataclass
class Lab:
    client: TestClient
    cfg: Config
    sessions: sessionmaker
    tenants: dict[str, str]
    repos: dict[str, str]
    wire: list[tuple[str, int, int, int]] = field(default_factory=list)
    lock: Lock = field(default_factory=Lock)

    def headers(self, actor, key=None):
        headers = {"Authorization": "Bearer " + actor}
        if key:
            headers["Idempotency-Key"] = key
        return headers

    def submit(self, actor, key, code=202):
        query = {
            "repo_id": self.repos[actor],
            "prompt": f"请修正 stock.remaining，库存不能为负数。批次 {key}",
        }
        headers = self.headers(actor, key)
        preview = ok(self.client.post("/api/context/preview", headers=headers, json=query))
        data = dict(query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
        return ok(self.client.post(_TASKS, headers=headers, json=data), code)

    def retry(self, actor, task, key, code=202):
        return ok(
            self.client.post(
                f"{_TASKS}/{task['id']}/retry",
                headers=self.headers(actor, key),
                json={"confirm_remote": True},
            ),
            code,
        )

    def cancel(self, actor, task):
        return ok(self.client.post(f"{_TASKS}/{task['id']}/cancel", headers=self.headers(actor)))

    def get(self, actor, task):
        return ok(self.client.get(f"{_TASKS}/{task['id']}", headers=self.headers(actor)))

    def quota(self, actor, used):
        view = ok(self.client.get("/api/quota", headers=self.headers(actor)))
        limit = self.cfg.workspace_call_limits.get(self.tenants[actor], self.cfg.daily_call_limit)
        assert view["day"] == _NOW.date().isoformat()
        assert datetime.fromisoformat(view["reset_at"]) == datetime(2026, 5, 20, tzinfo=UTC)
        assert view["limit"] == limit and view["used"] == used
        assert view["remaining"] == limit - used and view["exhausted"] is (used == limit)

    def respond(self, request):
        payload = json.loads(json.loads(request.content)["messages"][-1]["content"])
        # A separate connection must see the charge, task counter and trace BEFORE the wire.
        with self.sessions() as db:
            task = db.scalars(
                select(Task).where(Task.prompt == payload["task"], Task.status == "running")
            ).one()
            used = db.scalar(select(DailyCalls.used).where(DailyCalls.workspace == task.workspace))
            receipt = db.get(EvidenceReceipt, task.id)
            assert receipt.patch_sha256 is None and len(receipt.frames) == task.usage["calls"]
            assert receipt.frames[-1]["seq"] == task.seq
            observation = (task.id, task.usage["calls"], model_events(db, task.id), used)
        with self.lock:
            self.wire.append(observation)
        answer = _EDIT if "sources" in payload else _PLAN
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    def work(self, handler=None):
        cfg = replace(self.cfg, keys={}, key="synthetic-worker")
        return worker.work_once(cfg, self.sessions, httpx.MockTransport(handler or self.respond))

    def audit(self, actor, tasks, used):
        self.quota(actor, used)
        workspace = self.tenants[actor]
        ids = {t["id"] for t in tasks}
        actual = Counter()
        for tid, calls, models, charged in self.wire:
            if tid in ids:
                actual[tid] += 1
                assert actual[tid] == calls == models
                assert calls <= charged <= used
        assert actual.total() == used
        with self.sessions() as db:
            counters = db.scalars(select(DailyCalls).where(DailyCalls.workspace == workspace)).all()
            assert sum(c.used for c in counters) == used
            assert all(str(c.day) == _NOW.date().isoformat() for c in counters)
            rows = db.scalars(select(Task).where(Task.workspace == workspace)).all()
            assert {row.id for row in rows} == ids
            for row in rows:
                timestamps = db.scalars(
                    select(Trace.at).where(Trace.task_id == row.id, Trace.kind == "model")
                ).all()
                assert row.usage["calls"] == len(timestamps) == actual[row.id]
                proof = db.get(EvidenceReceipt, row.id)
                if not timestamps:
                    assert proof is None
                else:
                    assert len(proof.frames) == len(timestamps)
                    assert bool(proof.patch_sha256) == bool(row.diff)
                assert all(datetime.fromisoformat(at) == _NOW for at in timestamps)
                assert row.status not in ("queued", "running") and row.lease is None
        result = [self.get(actor, t) for t in tasks]
        assert all(t["usage"]["calls"] == actual[t["id"]] for t in result)
        return result


_A, _B = "a" * 32, "b" * 32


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
        pytest.fail("live transport is forbidden in quota tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(quota, "now_utc", lambda: _NOW)
    database = f"sqlite:///{tmp_path}/quota.db"
    if request.param == "postgres":
        database = os.environ["REPOMIND_TEST_PG"]
        assert database.startswith("postgresql+psycopg://")
    tenants = {actor: "quota-" + uid() for actor in (_A, _B)}
    repos = {actor: uid() for actor in tenants}
    cfg = Config(
        database=database,
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid/v1",
        daily_call_limit=3,
        workspace_call_limits={tenants[_B]: 1},
        keys={token: Principal(tenant, "Alice", "developer") for token, tenant in tenants.items()},
    )
    with TestClient(create_app(cfg)) as client:
        with client.app.state.sessions() as db:
            factory = sessionmaker(db.get_bind(), expire_on_commit=False)
        scope = list(tenants.values())

        @event.listens_for(factory, "do_orm_execute")
        def only_test_jobs(state):
            # take_job is a global queue. Fence its candidate SELECT to these synthetic
            # tenants, leaving locking, lease CAS, transaction and usage logic untouched.
            if state.is_select:
                state.statement = state.statement.options(
                    with_loader_criteria(Task, Task.workspace.in_(scope))
                )

        with factory.begin() as db:
            for actor, tenant in tenants.items():
                db.add(
                    Repo(
                        id=repos[actor],
                        workspace=tenant,
                        name="quota-fixture",
                        sample=False,
                        revision=digest(_FILES),
                        files=_FILES,
                        graph=build_index(_FILES),
                    )
                )
        try:
            yield Lab(client, cfg, factory, tenants, repos)
        finally:
            with factory.begin() as db:
                remaining = db.scalars(
                    update(Task)
                    .where(Task.workspace.in_(scope), Task.status.in_(("queued", "running")))
                    .values(status="failed", lease=None, lease_until=0, error="Fixture teardown")
                    .returning(Task)
                )
                for task in remaining:
                    append(db, task, "failed", "Fixture teardown")


def test_six_workers_share_one_hard_cap_without_charging_the_other_workspace(lab, monkeypatch):
    first = [lab.submit(_A, f"alpha-{i:03}") for i in range(6)]
    second = [lab.submit(_B, f"bravo-{i:03}") for i in range(2)]
    parties = len(first) + len(second)
    gate = Barrier(parties, timeout=30)
    take_job = worker.take_job

    def synchronized_claim(sessions):
        # SQLite can lose the candidate CAS to a sibling. Retry a lost claim, never a call.
        for _ in range(parties):
            job = take_job(sessions)
            if job:
                gate.wait()
                return job
        raise AssertionError("no independent job claimed")

    # No task can obtain its second unit before all four permits are in use.
    in_flight = Barrier(4, timeout=20)

    def wait_for_capacity(request):
        response = lab.respond(request)
        in_flight.wait()
        return response

    monkeypatch.setattr(worker, "take_job", synchronized_claim)
    with ThreadPoolExecutor(max_workers=parties) as pool:
        results = [pool.submit(lab.work, wait_for_capacity) for _ in range(parties)]
        assert all(f.result(timeout=55) for f in results)
    assert len(lab.wire) == 4
    for actor, tasks, cap in ((_A, first, 3), (_B, second, 1)):
        for task in lab.audit(actor, tasks, cap):
            assert task["status"] == "failed"
            assert task["diagnosis"]["code"] == "workspace_quota"
            assert task["usage"]["calls"] <= 1
    lab.submit(_A, "after-cap", 429)
    assert lab.submit(_A, "alpha-000")["id"] == first[0]["id"]
    lab.audit(_A, first, 3)


def test_last_remaining_call_stops_before_edit_and_replays_survive_exhaustion(lab):
    parent = lab.submit(_B, "last-unit")
    lab.cancel(_B, parent)
    lab.quota(_B, 0)
    child = lab.retry(_B, parent, "last-retry")
    assert lab.work()
    _, failed = lab.audit(_B, [parent, child], 1)
    assert failed["status"] == "failed" and failed["diagnosis"]["code"] == "workspace_quota"
    assert failed["usage"]["calls"] == 1 and not failed["diff"]
    lab.submit(_B, "new-blocked", 429)
    lab.retry(_B, child, "next-retry", 429)
    assert lab.submit(_B, "last-unit")["id"] == parent["id"]
    assert lab.retry(_B, parent, "last-retry")["id"] == child["id"]
    lab.audit(_B, [parent, child], 1)
    lab.quota(_A, 0)


@pytest.mark.parametrize("interruption", ["cancel", "expire"])
@pytest.mark.parametrize("sent", [False, True], ids=["before-registration", "in-flight"])
def test_revocation_charges_only_the_registered_call(lab, monkeypatch, interruption, sent):
    task = lab.submit(_A, "blocked-wire")
    started, release = Event(), Event()

    def pause():
        started.set()
        assert release.wait(timeout=30)

    def paused(request):
        response = lab.respond(request)
        if sent:
            pause()
        return response

    if not sent:
        record = worker.record

        def before_registration(sessions, task_id, token, kind, *args, **kwargs):
            if kind == "model":
                pause()
            return record(sessions, task_id, token, kind, *args, **kwargs)

        monkeypatch.setattr(worker, "record", before_registration)

    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(lab.work, paused)
        try:
            assert started.wait(timeout=20)
            lab.quota(_A, int(sent))
            if interruption == "cancel":
                lab.cancel(_A, task)
            else:
                with lab.sessions.begin() as db:
                    db.get(Task, task["id"]).lease_until = 0
                assert not lab.work()
        finally:
            release.set()
        assert work.result(timeout=25)
    assert not lab.work()
    (result,) = lab.audit(_A, [task], int(sent))
    assert result["status"] == ("cancelled" if interruption == "cancel" else "failed")
    assert result["usage"]["calls"] == int(sent)


def test_evidence_replays_after_competing_requests_and_rejects_empty_balance(lab):
    tasks = [lab.submit(_A, f"evidence-proof-{i}") for i in (1, 2)]
    assert lab.work() and lab.work()
    done, blocked = lab.audit(_A, tasks, 3)
    if done["status"] != "pending_review":
        done, blocked = blocked, done
    path = f"{_TASKS}/{done['id']}/evidence"
    assert blocked["diagnosis"]["code"] == "workspace_quota"
    assert lab.client.get(path, headers=lab.headers(_B)).status_code == 404
    denied = f"{_TASKS}/{blocked['id']}/evidence"
    assert lab.client.get(denied, headers=lab.headers(_A)).status_code == 409
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(
            pool.map(lambda _: ok(lab.client.get(path, headers=lab.headers(_A))), range(8))
        )
    assert all(r == reports[0] for r in reports)
    assert reports[0]["status"] == "recorded" and reports[0]["hunks"][0]["edit_coverage"] == "full"
    lab.audit(_A, tasks, 3)


def test_failed_charge_transaction_cannot_send_or_reserve_an_orphan_unit(lab):
    first = lab.submit(_A, "rollback-first")
    with lab.sessions() as db:
        engine = db.get_bind()
    interrupted = Event()

    def fail_after_write(conn, cursor, sql, params, ctx, many):
        if DailyCalls.__tablename__ in sql and ctx.isupdate:
            interrupted.set()
            raise RuntimeError("synthetic precommit interruption")

    event.listen(engine, "after_cursor_execute", fail_after_write)
    try:
        assert lab.work()
    finally:
        event.remove(engine, "after_cursor_execute", fail_after_write)
    assert interrupted.is_set() and not lab.wire
    (failed,) = lab.audit(_A, [first], 0)
    assert failed["status"] == "failed"
    second = lab.submit(_A, "rollback-next")
    assert lab.work()
    assert lab.audit(_A, [first, second], 2)[1]["status"] == "pending_review"
