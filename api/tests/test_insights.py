"""Exercise the same metadata-only query in SQLite and an opt-in disposable PostgreSQL."""

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import insights
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import Repo, Task, TaskFailure, TaskRetry, Trace
from repomind.worker import work_once
from sqlalchemy import event, insert, update

END = datetime(2026, 12, 19, 8, 17, 13, 132456, tzinfo=timezone.utc)
SECRET = "private-fixture-marker"
AUTHOR = "a" * 32
LEAD = "b" * 32
OTHER = "c" * 32


def auth(token=AUTHOR):
    return {"Authorization": "Bearer " + token}


def iso(dt):
    return dt.isoformat(timespec="microseconds")


def row(repo, created, status="failed", mode="remote", usage=None):
    return dict(
        id=uuid4().hex,
        workspace=repo.workspace,
        repo_id=repo.id,
        requested_by=SECRET,
        prompt=SECRET,
        mode=mode,
        model=SECRET,
        idem=uuid4().hex,
        status=status,
        created_at=iso(created),
        updated_at=iso(END),
        summary=SECRET,
        diff=SECRET,
        error=SECRET,
        plan=[SECRET],
        refs=[{"snippet": SECRET}],
        checks=[{"detail": SECRET}],
        review={"comment": SECRET},
        usage=usage or {"calls": 0, "input_tokens": 0, "output_tokens": 0},
    )


def add(db, repo, created, *, code=None, events=(), **fields):
    task = Task(**row(repo, created, **fields))
    db.add(task)
    db.flush()
    if code:
        db.add(TaskFailure(task_id=task.id, code=code))
    for seq, (kind, offset) in enumerate(events, 1):
        db.add(
            Trace(
                task_id=task.id,
                seq=seq,
                kind=kind,
                at=iso(created + timedelta(milliseconds=offset)),
                message=SECRET,
                paths=[SECRET],
            )
        )
    return task.id


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not os.environ.get("REPOMIND_TEST_PG"), reason="requires disposable PostgreSQL"
            ),
        ),
    ]
)
def metrics(tmp_path, request, monkeypatch):
    url = f"sqlite:///{tmp_path}/team.db"
    if request.param == "postgres":
        url = os.environ["REPOMIND_TEST_PG"]
        assert url.startswith("postgresql+psycopg://")
    workspace = "obs-" + uuid4().hex
    cfg = Config(
        demo=False,
        embedded=False,
        database=url,
        keys={
            AUTHOR: Principal(workspace, SECRET, "developer"),
            LEAD: Principal(workspace, "Lead", "reviewer"),
            OTHER: Principal(workspace + "B", SECRET, "developer"),
        },
    )
    monkeypatch.setattr(insights, "_now", lambda: END)
    with TestClient(create_app(cfg)) as c:
        sessions = c.app.state.sessions
        with sessions.begin() as db:
            repos = [
                Repo(
                    workspace=w,
                    name=SECRET,
                    files={"private.py": SECRET},
                    graph={},
                    revision=SECRET,
                )
                for w in (workspace, workspace, workspace + "B")
            ]
            db.add_all(repos)
        try:
            yield SimpleNamespace(
                c=c, sessions=sessions, first=repos[0], second=repos[1], foreign=repos[2]
            )
        finally:
            # No queued synthetic row may leak into a later worker-pool test.
            with sessions.begin() as db:
                db.execute(
                    update(Task)
                    .where(
                        Task.workspace.in_([workspace, workspace + "B"]),
                        Task.status.in_(["queued", "running"]),
                    )
                    .values(status="cancelled")
                )


def read(lab, **params):
    return lab.c.get("/api/insights", params=params, headers=auth()).raise_for_status().json()


def test_rolling_boundaries_tenant_modes_and_least_data(metrics):
    m = metrics
    start = END - timedelta(days=1)
    with m.sessions.begin() as db:
        first = add(
            db,
            m.first,
            start,
            code="provider_timeout",
            usage={"calls": 3, "reported_calls": 2, "input_tokens": 75, "output_tokens": 9},
            events=[
                ("queued", 0),
                ("started", 5),
                ("model", 8),
                ("usage", 16),
                ("repair", 19),
                ("failed", 26),
            ],
        )
        second = add(
            db,
            m.second,
            start + timedelta(hours=1),
            status="approved",
            usage={"calls": 2, "input_tokens": 5000, "output_tokens": 7000},
            events=[
                ("queued", 0),
                ("started", 10),
                ("proposal", 15),
                ("verification", 42),
                ("repair", 43),
                ("proposal", 48),
                ("impact", 49),
                ("verification", 51),
                ("ready", 59),
                ("approved", 106),
            ],
        )
        db.add(TaskRetry(parent_id=first, child_id=second))
        last = add(db, m.first, END - timedelta(microseconds=1), code="provider_timeout")
        add(db, m.first, END, status="approved")
        add(db, m.first, start - timedelta(microseconds=1), status="running")
        add(db, m.foreign, start + timedelta(hours=2), code="provider_auth")
        add(
            db,
            m.first,
            start + timedelta(hours=2),
            mode="demo",
            status="pending_review",
            usage={"calls": 1, "reported_calls": 1, "input_tokens": 99, "output_tokens": 99},
        )
    engine = m.sessions.kw["bind"]
    queries = []

    def inspect(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement.lower())

    event.listen(engine, "before_cursor_execute", inspect)
    try:
        r = read(m, days=1)
    finally:
        event.remove(engine, "before_cursor_execute", inspect)
    assert len(queries) == 1
    for col in (
        "prompt",
        "tasks.diff",
        "summary",
        "checks",
        "tasks.refs",
        "tasks.plan",
        "error",
        "requested_by",
        "repositories",
        "task_events.message",
        "task_events.paths",
    ):
        assert col not in queries[0]
    assert r["total"] == 3 and r["mode"] == "remote" and not r["truncated"]
    assert r["window_start"] == iso(start) and r["window_end"] == iso(END)
    assert len(r["trend"]) == 24 and sum(b["total"] for b in r["trend"]) == 3
    assert r["trend"][0]["failed"] == r["trend"][-1]["failed"] == 1
    assert r["trend"][1]["ready"] == 1
    assert r["repairs"] == 2 and r["recovered"] == r["retries"] == 1
    assert r["usage"] == {"calls": 5, "reported_calls": 2, "input_tokens": 75, "output_tokens": 9}
    assert r["statuses"]["failed"] == 2 and r["statuses"]["approved"] == 1
    assert r["latency"] == {
        "queue": dict(count=2, p50_ms=5, p95_ms=10),
        "model": dict(count=1, p50_ms=8, p95_ms=8),
        "execution": dict(count=2, p50_ms=21, p95_ms=49),
        "verification": dict(count=2, p50_ms=3, p95_ms=27),
        "review": dict(count=1, p50_ms=47, p95_ms=47),
    }
    assert [x["task_id"] for x in r["failures"]] == [last, first]
    assert len(r["diagnoses"]) == 1 and r["diagnoses"][0]["count"] == 2
    assert r["diagnoses"][0]["code"] == "provider_timeout" and SECRET not in json.dumps(r)
    assert read(m, days=1, repo_id=m.first.id)["total"] == 2
    assert read(m, days=1, repo_id=m.second.id)["scope"] == "repository"
    assert read(m)["total"] == 4 and len(read(m, days=30)["trend"]) == 30
    assert read(m, mode="demo")["usage"] == {
        "calls": 0,
        "reported_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
    }
    assert m.c.get("/api/insights", headers=auth(LEAD), params={"days": 1}).json() == r
    assert m.c.get("/api/insights", headers=auth(OTHER)).json()["total"] == 1
    export = m.c.get("/api/insights/report", headers=auth(LEAD), params={"days": 1})
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/html")
    assert "repomind-insights-remote-1d.html" in export.headers["content-disposition"]
    assert "no-store" in export.headers["cache-control"]
    for needle in (SECRET, m.first.id, m.first.workspace, first, last, second, m.foreign.id):
        assert needle not in export.text


def test_bad_filters_and_cross_workspace_never_return_an_aggregate(metrics):
    m = metrics
    for path in ("/api/insights", "/api/insights/report"):
        assert m.c.get(path).status_code == 401
        for bad in [{"days": 0}, {"days": "07"}, {"days": 8}, {"mode": "all"}, {"repo_id": ""}]:
            assert m.c.get(path, headers=auth(), params=bad).status_code == 422
        for repo in (m.foreign.id, "no-such-repo"):
            assert m.c.get(path, headers=auth(), params={"repo_id": repo}).status_code == 404
    empty = read(m)
    assert empty["total"] == 0 and sum(empty["statuses"].values()) == 0
    assert all(x == dict(count=0, p50_ms=None, p95_ms=None) for x in empty["latency"].values())
    assert empty["diagnoses"] == empty["failures"] == []


def test_sample_limit_deterministic_ties_and_unknown_codes(metrics):
    m = metrics
    timestamp = END - timedelta(hours=2)
    flat = [row(m.first, timestamp) for _ in range(2000)]
    with m.sessions.begin() as db:
        db.execute(insert(Task.__table__), flat)
        db.add(TaskFailure(task_id=flat[0]["id"], code=SECRET))
    r = read(m)
    assert not r["truncated"] and r["total"] == 2000
    with m.sessions.begin() as db:
        add(db, m.first, timestamp - timedelta(microseconds=1), status="approved")
    limited = read(m)
    assert limited["limit"] == limited["total"] == 2000 and limited["truncated"]
    assert limited["statuses"]["approved"] == 0
    assert len(limited["diagnoses"]) == 1 and limited["diagnoses"][0]["code"] == "task_failed"
    assert [f["task_id"] for f in limited["failures"]] == sorted(
        (t["id"] for t in flat), reverse=True
    )[:12]
    assert SECRET not in json.dumps(limited)


def test_seeded_replay_never_claims_model_calls(tmp_path):
    config = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(config)) as c:
        r = c.get("/api/insights").raise_for_status().json()
        assert r["mode"] == "demo" and r["usage"]["calls"] == 0
        assert r["total"] == 1 and r["statuses"]["pending_review"] == 1
        assert r["latency"]["execution"]["count"] == r["latency"]["queue"]["count"] == 0


def test_real_worker_failure_records_only_known_code(tmp_path):
    from scripts.agentbench.cases import CASES
    from scripts.agentbench.runner import _upload

    cfg = Config(
        database=f"sqlite:///{tmp_path}/worker.db",
        embedded=False,
        demo=False,
        keys={AUTHOR: Principal("private-team", "Author", "developer")},
        provider="openai",
        base_url="https://fixture.invalid",
        model="unit",
        key="unused-fixture",
    )
    with TestClient(create_app(cfg), headers=auth()) as c:
        case = CASES[0]
        repo = _upload(c, case)
        body = dict(repo_id=repo["id"], prompt=case.prompt)
        preview = c.post("/api/context/preview", json=body).raise_for_status().json()
        task = (
            c.post(
                "/api/tasks",
                headers={"Idempotency-Key": "failure-fixture"},
                json=dict(
                    body, mode="remote", context_digest=preview["digest"], confirm_remote=True
                ),
            )
            .raise_for_status()
            .json()
        )
        assert work_once(
            cfg,
            c.app.state.sessions,
            httpx.MockTransport(lambda _: httpx.Response(429, text=SECRET)),
        )
        r = c.get("/api/insights").raise_for_status().json()
        assert r["usage"]["calls"] == 1 and r["usage"]["reported_calls"] == 0
        assert r["failures"][0]["task_id"] == task["id"]
        assert r["diagnoses"][0]["code"] == "provider_rate_limit"
        assert SECRET not in json.dumps(r)
        assert r["latency"]["execution"]["count"] == 1 and r["latency"]["model"]["count"] == 0
