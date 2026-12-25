"""HTTP/worker attempt chains: no real inference, no real source, no detached services."""

import io
import json
import zipfile
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_PROMPT
from repomind.store import Base, RouteBinding, Task, TaskRetry
from repomind.worker import work_once
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.orm import sessionmaker


def idem(key):
    return {"Idempotency-Key": key}


@pytest.fixture
def demo(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(cfg)) as c:
        data = {
            "repo_id": c.get("/api/repos").json()[0]["id"],
            "mode": "demo",
            "prompt": SAMPLE_PROMPT,
        }
        parent = (
            c.post("/api/tasks", json=data, headers=idem("create-001")).raise_for_status().json()
        )
        yield c, data, "/api/tasks/" + parent["id"]


def test_cancel_is_terminal_idempotent_and_resumable(demo):
    c, _, url = demo
    first = (
        c.post(url + "/cancel", json={"reason": "  等待\n新验收条件  "}).raise_for_status().json()
    )
    assert first["status"] == "cancelled" and first["diagnosis"]["code"] == "cancelled"
    assert c.post(url + "/cancel", json={"reason": "改写原因"}).json() == first
    assert not work_once(Config(), c.app.state.sessions)
    events = c.get(url + "/events").json()
    assert [(e["seq"], e["kind"]) for e in events] == [(1, "queued"), (2, "cancelled")]
    assert "等待 新验收条件" in events[-1]["message"] and "改写" not in events[-1]["message"]
    tail = c.get(url + "/stream?after=0", headers={"Last-Event-ID": "1"}).text
    assert tail.startswith("id: 2\n") and json.loads(tail.split("data: ")[1]) == events[-1]
    assert c.get(url + "/stream?after=2").text == ""
    for path in ("/patch", "/handoff"):
        assert c.get(url + path).status_code == 409
    assert (
        c.post(
            url + "/review",
            json={"decision": "approve", "comment": "OK"},
            headers={"X-Demo-Role": "reviewer"},
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"reason": "x" * 241},
        {"reason": "prefix\u202esuffix"},
        {"reason": "Bearer\n" + "x" * 16},
        {"reason": "sk-" + "a" * 20},
        {"reason": "x\u0000x"},
        {"reason": 5},
        {"reason": "ok", "actor": "Morgan"},
    ],
)
def test_cancel_rejects_invalid_input_without_persisting(demo, invalid):
    c, _, url = demo
    assert c.post(url + "/cancel", json=invalid).status_code == 422
    assert c.get(url).json()["status"] == "queued"
    assert len(c.get(url + "/events").json()) == 1


def test_attempt_chain_links_survive_worker_review_and_key_replays(demo):
    c, data, url = demo
    assert c.post(url + "/retry", json={}, headers=idem("no-retry")).status_code == 409
    root = c.post(url + "/cancel").raise_for_status().json()["id"]
    assert c.post(url + "/retry", json={}, headers=idem("create-001")).status_code == 409
    assert c.post(url + "/retry", json={}).status_code == 422
    assert (
        c.post(url + "/retry", json={"prompt": "change it"}, headers=idem("new-task")).status_code
        == 422
    )
    child = c.post(url + "/retry", json={}, headers=idem("attempt-2")).raise_for_status().json()
    assert child["retry_of"] == root and not child["retry_id"]
    assert c.post("/api/tasks", json=data, headers=idem("attempt-2")).status_code == 409
    assert (
        c.post("/api/tasks", json=data, headers=idem("create-001")).json()["retry_id"]
        == child["id"]
    )
    second = "/api/tasks/" + child["id"]
    c.post(second + "/cancel").raise_for_status()
    assert c.post(second + "/retry", json={}, headers=idem("attempt-2")).status_code == 409
    final = c.post(second + "/retry", json={}, headers=idem("attempt-3")).raise_for_status().json()
    third = "/api/tasks/" + final["id"]
    assert work_once(Config(), c.app.state.sessions)
    assert c.get(third).json()["status"] == "pending_review"
    assert c.post(third + "/cancel").status_code == 409
    assert c.post(third + "/retry", json={}, headers=idem("attempt-4")).status_code == 409
    approved = (
        c.post(
            third + "/review",
            json={"decision": "approve", "comment": "ok"},
            headers={"X-Demo-Role": "reviewer"},
        )
        .raise_for_status()
        .json()
    )
    assert approved["retry_of"] == child["id"] and approved["diagnosis"] is None
    assert c.post(second + "/retry", json={}, headers=idem("attempt-3")).json() == approved
    assert c.post(third + "/cancel").status_code == 409
    assert c.post(third + "/retry", json={}, headers=idem("attempt-4")).status_code == 409
    queries = []
    engine = c.app.state.sessions.kw["bind"]

    def count(conn, cursor, stmt, params, context, many):
        if stmt.lstrip().upper().startswith("SELECT"):
            queries.append(stmt)

    event.listen(engine, "before_cursor_execute", count)
    try:
        views = {t["id"]: t for t in c.get("/api/tasks").json()}
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(queries) == 2
    assert views[root]["retry_id"] == child["id"]
    assert views[child["id"]]["retry_of"] == root
    assert views[child["id"]]["retry_id"] == final["id"]
    assert views[final["id"]] == approved


def test_upgrade_adds_retry_links_without_rewriting_legacy_tasks(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/legacy.db", embedded=False)
    # Boot a pre-retry schema, including one pre-existing queued row with no linkage.
    engine = create_engine(cfg.database)
    Base.metadata.create_all(
        engine, tables=[t for t in Base.metadata.sorted_tables if t.name != TaskRetry.__tablename__]
    )

    sessions = sessionmaker(engine)
    seed(cfg, sessions)
    with sessions.begin() as db:
        demo = db.scalar(select(Task))
        original = Task(
            workspace=demo.workspace,
            repo_id=demo.repo_id,
            mode=demo.mode,
            requested_by=demo.requested_by,
            prompt=demo.prompt,
            idem="pre-upgrade",
        )
        db.add(original)
        db.flush()
        path = "/api/tasks/" + original.id
    assert not inspect(engine).has_table("task_retries")
    engine.dispose()

    with TestClient(create_app(cfg)) as c:
        legacy = c.get(path).raise_for_status().json()
        assert legacy["status"] == "queued" and legacy["retry_of"] is None
        c.post(path + "/cancel").raise_for_status()
        retry = (
            c.post(path + "/retry", json={}, headers=idem("post-upgrade")).raise_for_status().json()
        )
    with TestClient(create_app(cfg)) as restarted:
        assert restarted.get(path).json()["retry_id"] == retry["id"]
        assert restarted.get("/api/tasks/" + retry["id"]).json()["retry_of"] == legacy["id"]


def test_enqueue_never_deserializes_source_archive(demo):
    c, data, url = demo
    c.post(url + "/cancel").raise_for_status()
    queries = []
    engine = c.app.state.sessions.kw["bind"]

    def count(conn, cursor, stmt, params, context, many):
        if "FROM repositories" in stmt:
            queries.append(stmt)

    event.listen(engine, "before_cursor_execute", count)
    try:
        c.post("/api/tasks", json=data, headers=idem("new-enqueue")).raise_for_status()
        c.post(url + "/retry", json={}, headers=idem("new-retry")).raise_for_status()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(queries) == 2
    assert not any("repositories.graph" in q or "repositories.files" in q for q in queries)


@pytest.fixture
def remote(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/remote.db",
        embedded=False,
        demo=False,
        provider="openai",
        base_url="https://example.invalid/v1",
        model="synthetic",
        key="mock",
        keys={"d" * 32: Principal("App", "dev", "developer")},
    )
    headers = {"Authorization": "Bearer " + "d" * 32}
    with TestClient(create_app(cfg), headers=headers) as c:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("maths.py", "def plus(a, b):\n    return a + b\n")
        repo = (
            c.post("/api/repos", files={"file": ("maths.zip", archive.getvalue())})
            .raise_for_status()
            .json()
        )
        request = {"repo_id": repo["id"], "prompt": "Add docs for plus"}
        preview = c.post("/api/context/preview", json=request).raise_for_status().json()
        data = dict(**request, mode="remote", context_digest=preview["digest"], confirm_remote=True)
        task = c.post("/api/tasks", json=data, headers=idem("original")).raise_for_status().json()
        yield cfg, c, "/api/tasks/" + task["id"]


def test_inflight_response_cannot_revive_or_continue_cancelled_attempt(remote):
    cfg, c, url = remote
    calls = []

    def reply(request):
        calls.append(request.url)
        c.post(url + "/cancel", json={"reason": "暂停"}).raise_for_status()
        payload = {"plan": ["update docs"], "paths": ["maths.py"]}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 42},
            },
        )

    assert work_once(cfg, c.app.state.sessions, httpx.MockTransport(reply))
    assert len(calls) == 1
    stopped = c.get(url).json()
    assert stopped["status"] == "cancelled" and stopped["diagnosis"]["code"] == "cancelled_remote"
    assert stopped["usage"] == {
        "calls": 1,
        "input_tokens": 0,
        "output_tokens": 0,
        "reported_calls": 0,
    }
    assert not stopped["plan"] and not stopped["diff"]
    assert [e["kind"] for e in c.get(url + "/events").json()][-2:] == ["model", "cancelled"]
    assert not work_once(cfg, c.app.state.sessions, httpx.MockTransport(reply))
    for body in ({}, {"confirm_remote": False}, {"confirm_remote": "true"}, {"confirm_remote": 1}):
        assert c.post(url + "/retry", json=body, headers=idem("new-attempt")).status_code == 422
    child = (
        c.post(url + "/retry", json={"confirm_remote": True}, headers=idem("new-attempt"))
        .raise_for_status()
        .json()
    )
    assert child["usage"] == dict(calls=0, input_tokens=0, output_tokens=0, reported_calls=0)
    assert not child["refs"] and not child["diagnosis"]
    with c.app.state.sessions() as db:
        assert db.get(RouteBinding, child["id"]).route_id == cfg.route_id
    assert work_once(
        cfg,
        c.app.state.sessions,
        httpx.MockTransport(lambda _: httpx.Response(429, text="private message")),
    )
    failed_url = "/api/tasks/" + child["id"]
    failed = c.get(failed_url).json()
    assert failed["diagnosis"]["code"] == "provider_rate_limit"
    assert "private message" not in json.dumps(failed)
    assert c.post(failed_url + "/cancel").status_code == 409
    retry = (
        c.post(failed_url + "/retry", json={"confirm_remote": True}, headers=idem("third-try"))
        .raise_for_status()
        .json()
    )
    assert retry["retry_of"] == child["id"] and retry["usage"]["calls"] == 0


@pytest.mark.parametrize("change", ["base_url", "model", "provider", "missing"])
def test_retry_never_reroutes_original_request(remote, change):
    cfg, c, url = remote
    origin = c.post(url + "/cancel").raise_for_status().json()
    if change == "missing":
        with c.app.state.sessions.begin() as db:
            db.delete(db.get(RouteBinding, origin["id"]))
    else:
        cfg = replace(
            cfg,
            **{
                change: {
                    "base_url": "https://other.invalid/v1",
                    "model": "other",
                    "provider": "anthropic",
                }[change]
            },
        )
    with TestClient(create_app(cfg), headers=c.headers) as other:
        response = other.post(
            url + "/retry", json={"confirm_remote": True}, headers=idem("no-route")
        )
        assert response.status_code == 409
        assert other.get("/api/tasks").json() == [origin]
        with other.app.state.sessions() as db:
            assert db.get(TaskRetry, origin["id"]) is None
            assert db.scalars(select(Task.id)).all() == [origin["id"]]
