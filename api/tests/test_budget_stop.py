"""Count a blocked edit as an attempted JSON construction, never as a provider call."""

import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import store
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.provider import Remote
from repomind.worker import work_once
from sqlalchemy import event

from api.tests import test_payload_rehearsal as fixture

PEER, REVIEWER, OTHER = (c * 32 for c in "brz")
TEAM = {
    fixture.DEV: Principal("studio", "Alex", "developer"),
    PEER: Principal("studio", "Ben", "developer"),
    REVIEWER: Principal("studio", "Casey", "reviewer"),
    OTHER: Principal("external", "Alex", "developer"),
}
ERROR = "上下文超出预算，请缩小任务范围"


def auth(actor):
    return {"Authorization": "Bearer " + actor}


def config(tmp_path, provider):
    return Config(
        database=f"sqlite:///{tmp_path}/budget.db",
        demo=False,
        embedded=False,
        provider=provider,
        base_url="https://fixture.invalid",
        model="fixture",
        keys=TEAM,
        daily_call_limit=5,
    )


def snapshots(c, tid):
    url = "/api/tasks/" + tid
    task = c.get(url).raise_for_status().json()
    history = c.get("/api/tasks", headers=auth(REVIEWER)).raise_for_status().json()
    assert history == [task]
    assert c.get(url, headers=auth(PEER)).raise_for_status().json() == task
    return (
        task,
        c.get(url + "/events").raise_for_status().json(),
        c.get(url + "/attempts").raise_for_status().json(),
    )


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


def execute(c, cfg, monkeypatch, minimum, steps):
    tid, sources, forecast = fixture.submit(c, minimum, monkeypatch)
    boundary = []
    requests = []
    original = Remote.ask

    def observe(remote, system, payload, schema):
        # The worker constructs one more payload than it can actually send.
        boundary.append(fixture.encode(payload))
        return original(remote, system, payload, schema)

    def reply(request):
        assert request.url.host == "fixture.invalid"
        requests.append(json.loads(request.content)["messages"][-1]["content"])
        answer = (
            dict(plan=steps, paths=list(fixture.PATHS))
            if len(requests) == 1
            else dict(
                summary="修改规则",
                edits=[
                    dict(
                        path=fixture.PATHS[0],
                        before="missing_anchor",
                        after=fixture.AFTER + "TRUNCATED_PRIVATE_TAIL",
                    )
                ],
            )
        )
        text = fixture.encode(answer)
        if cfg.provider == "anthropic":
            return httpx.Response(
                200,
                json=dict(
                    content=[dict(type="text", text=text)],
                    stop_reason="end_turn",
                    usage=dict(input_tokens=15, output_tokens=4),
                ),
            )
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(message=dict(content=text), finish_reason="stop")],
                usage=dict(prompt_tokens=15, completion_tokens=4),
            ),
        )

    worker = replace(cfg, keys={}, key=fixture.WORKER)
    with monkeypatch.context() as m:
        m.setattr(Remote, "ask", observe)
        transport = httpx.MockTransport(reply)
        assert work_once(worker, c.app.state.sessions, transport)
        assert not work_once(worker, c.app.state.sessions, transport)

    initial = fixture.payload(sources, steps)
    repair = len(initial) <= 48000
    assert boundary[1] == initial
    assert len(boundary) == 2 + int(repair) and boundary[:-1] == requests
    assert all(len(raw) <= 48000 and fixture.HIDDEN not in raw for raw in requests)
    stopped = json.loads(boundary[-1])
    assert stopped["sources"] == sources and len(boundary[-1]) > 48000
    if repair:
        assert stopped["previous_edits"] == [dict(path=fixture.PATHS[0], after=fixture.AFTER)]
        assert stopped["diagnostic"]
    else:
        assert "previous_edits" not in stopped and "diagnostic" not in stopped
    size = len(boundary[-1])
    facts = dict(
        characters=size,
        source_json=len(fixture.encode(sources)),
        limit=48000,
        over_by=size - 48000,
        repair_extra=size - len(initial),
    )
    assert 0 <= facts["repair_extra"] <= forecast["repair_extra_max"]
    assert facts["source_json"] == forecast["source_json"]
    return tid, facts


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize(
    "minimum,steps,stage",
    [
        (48001, fixture.SHORT, "edit"),
        (40000, fixture.LONG, "edit"),
        (47000, fixture.SHORT, "repair"),
    ],
    ids=["one-over", "escaped-plan", "repair"],
)
def test_registered_calls_and_terminal_budget_survive_restart(
    tmp_path, monkeypatch, caplog, provider, minimum, steps, stage
):
    cfg = config(tmp_path, provider)
    n = 1 if stage == "edit" else 2
    with TestClient(create_app(cfg), headers=auth(fixture.DEV)) as c:
        tid, facts = execute(c, cfg, monkeypatch, minimum, steps)
        frozen = snapshots(c, tid)
        task, events, report = frozen
        assert task["status"] == "failed" and task["error"] == ERROR
        assert not task["diff"] and task["review"] is None
        diagnosis = task["diagnosis"]
        assert set(diagnosis) == {"code", "stage", "title", "action", "budget"}
        assert diagnosis["code"] == "context_budget" and diagnosis["stage"] == stage
        assert diagnosis["title"] and diagnosis["action"]
        assert diagnosis["budget"] == facts
        assert all(type(v) is int for v in diagnosis["budget"].values())
        if minimum == 48001:
            assert facts["over_by"] == 1 and facts["repair_extra"] == 0
        assert task["usage"] == dict(
            calls=n, reported_calls=n, input_tokens=15 * n, output_tokens=4 * n
        )
        assert c.get("/api/quota").raise_for_status().json()["used"] == n
        kinds = [e["kind"] for e in events]
        assert kinds.count("model") == kinds.count("usage") == n
        assert kinds.count("repair") == int(stage == "repair") and kinds[-1] == "failed"
        assert report["status"] == "recorded" and report["context_digest"] == task["context_digest"]
        frames = report["attempts"]
        assert [r["stage"] for r in frames] == ["planning", "edit"][:n]
        assert [r["seq"] for r in frames] == [e["seq"] for e in events if e["kind"] == "model"]
        url = f"/api/tasks/{tid}"
        for suffix in ("", "/context", "/attempts"):
            assert c.get(url + suffix, headers=auth(OTHER)).status_code == 404
        assert c.get("/api/tasks", headers=auth(OTHER)).json() == []
        assert c.get(url + "/evidence").status_code == 409
        preview = c.get(url + "/context").raise_for_status().json()
        assert preview["digest"] == report["context_digest"]
        assert preview["excluded_paths"] == [fixture.HIDDEN]
        public = str((diagnosis, events, report, caplog.text))
        assert all(
            text not in public
            for text in (
                fixture.WORKER,
                fixture.MARKER,
                fixture.HIDDEN,
                "EXCLUDED_RECORD_MUST_NOT_LEAK",
                "TRUNCATED_PRIVATE_TAIL",
                "missing_anchor",
                "fixture.invalid",
                "中" * 10,
                "规则表",
            )
        )
        with c.app.state.sessions() as db:
            stop = db.get(store.BudgetStop, tid)
            assert stop.stage == stage
            for name in ("characters", "source_json", "limit", "repair_extra"):
                assert getattr(stop, name) == facts[name]
            receipt = db.get(store.EvidenceReceipt, tid)
            assert receipt.patch_sha256 is None and len(receipt.frames) == n
            assert db.get(store.TaskFailure, tid).code == "context_budget"

    # A later API without inference configured must read history, not recompute a new route.
    cold = replace(cfg, provider="off", model="", base_url="")
    with TestClient(create_app(cold), headers=auth(fixture.DEV)) as restarted:
        assert snapshots(restarted, tid) == frozen
        assert restarted.get("/api/quota").raise_for_status().json()["used"] == n
        assert restarted.get(url + "/context").raise_for_status().json() == preview


@pytest.mark.parametrize(
    "damage", ["legacy", "bad_stage", "wrong_turn", "limit", "not_over", "source", "extra"]
)
def test_legacy_or_inconsistent_measurements_fall_back_without_reconstruction(
    tmp_path, monkeypatch, damage
):
    cfg = config(tmp_path, "openai")
    with TestClient(create_app(cfg), headers=auth(fixture.DEV)) as c:
        tid, _ = execute(c, cfg, monkeypatch, 47000, fixture.SHORT)
        original, events, attempts = snapshots(c, tid)
        assert original["diagnosis"]["stage"] == "repair"
        with c.app.state.sessions.begin() as db:
            row = db.get(store.BudgetStop, tid)
            engine = db.get_bind()
            if damage == "legacy":
                db.delete(row)
            elif damage == "bad_stage":
                row.stage = "bogus"
            elif damage == "wrong_turn":
                row.stage = "edit"
                row.repair_extra = 0
            elif damage == "limit":
                row.limit = 10
            elif damage == "not_over":
                row.characters = 48000
            elif damage == "source":
                row.source_json = row.characters + 1
            else:
                row.repair_extra = -1
        statements = []

        def watch(conn, cursor, sql, params, context, many):
            statements.append(sql.lstrip().split()[0].upper())

        event.listen(engine, "before_cursor_execute", watch)
        try:
            task, reloaded, frames = snapshots(c, tid)
        finally:
            event.remove(engine, "before_cursor_execute", watch)
        assert set(statements) == {"SELECT"}
        assert reloaded == events and frames == attempts
        assert task["error"] == ERROR and task["usage"] == original["usage"]
        diagnosis = task["diagnosis"]
        assert set(diagnosis) == {"code", "title", "action"}
        assert diagnosis["code"] == "context_budget" and diagnosis["title"] and diagnosis["action"]
        assert "bogus" not in str(task)
        if damage == "legacy":
            with c.app.state.sessions() as db:
                assert db.get(store.BudgetStop, tid) is None
