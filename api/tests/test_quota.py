"""Request-level metering against synthetic tenants and HTTP adapters only."""

import io
import json
import runpy
import sys
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import quota
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import DailyCalls, Task, TaskCallLimit, TaskFailure, Trace
from repomind.worker import work_once
from sqlalchemy import delete, func, select, update

QUOTA = "/api/quota"
TASKS = "/api/tasks"
PREVIEW = "/api/context/preview"
OWNER = "d" * 32
REVIEWER = "r" * 32
OTHER = "b" * 32
TEAM = {
    OWNER: Principal("North", "Alex", "developer"),
    REVIEWER: Principal("North", "Bryn", "reviewer"),
    OTHER: Principal("South", "Alex", "developer"),
}
START = datetime(2028, 2, 29, 23, 59, 58, 950000, tzinfo=UTC)
AFTER = datetime(2028, 3, 1, tzinfo=UTC)
PLAN = dict(plan=["检查金额", "补上零下限"], paths=["main.py"])
EDIT = dict(
    summary="限制最小值", edits=[dict(path="main.py", before="return x", after="return max(0, x)")]
)
BAD = dict(summary="错误", edits=[dict(path="main.py", before="return x", after="return (")])


def auth(actor=OWNER, key=None):
    headers = {"Authorization": "Bearer " + actor}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def remaining(c, used, limit, actor=OWNER):
    response = c.get(QUOTA + "?workspace=South", headers=auth(actor))
    assert response.headers["cache-control"] == "no-store"
    result = ok(response)
    assert set(result) == {"day", "reset_at", "used", "limit", "remaining", "exhausted"}
    assert result["used"] == used and result["limit"] == limit
    assert result["remaining"] == (None if limit is None else max(0, limit - used))
    assert result["exhausted"] is (limit is not None and used >= limit)
    assert not any(s in response.text for s in ("North", "South", OWNER, REVIEWER, OTHER))
    return result


@pytest.mark.parametrize("controls", [{"daily_call_limit": 0}, {"workspace_call_limits": {"A": 9}}])
def test_live_probe_has_no_workspace_and_cannot_bypass_configured_limits(monkeypatch, controls):
    cfg = Config(demo=False, provider="openai", **controls)
    monkeypatch.setattr(Config, "load", lambda **options: cfg)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("HTTP"))
    with monkeypatch.context() as local:
        local.setattr("sys.path", list(sys.path))
        probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/sample.py"))
        with pytest.raises(SystemExit, match="Workspace quota"):
            probe["run_live"]()


@pytest.fixture
def clock(monkeypatch):
    instant = SimpleNamespace(value=START)
    monkeypatch.setattr(quota, "now_utc", lambda: instant.value)

    def offline(*args, **kwargs):
        pytest.fail("Unmocked request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    return instant


def config(tmp_path, limit=None, provider="openai", **overrides):
    return Config(
        database=f"sqlite:///{tmp_path}/quota.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        model="synthetic",
        provider=provider,
        base_url="https://example.invalid",
        daily_call_limit=limit,
        workspace_call_limits=overrides,
    )


@contextmanager
def client(cfg):
    with TestClient(create_app(cfg)) as c:
        yield c


def prepare(c, actor=OWNER):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("main.py", "def value(x):\n    return x\n")
    repo = ok(
        c.post("/api/repos", files={"file": ("tiny.zip", data.getvalue())}, headers=auth(actor)),
        201,
    )
    query = dict(repo_id=repo["id"], prompt="为 value 补充金额下限。", pinned_paths=["main.py"])
    preview = ok(c.post(PREVIEW, headers=auth(actor), json=query))
    return dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True)


def submit(c, body, key="quota-default", actor=OWNER):
    return c.post(TASKS, headers=auth(actor, key), json=body)


def run(c, cfg, answers, hook=None):
    sent = []

    def respond(request):
        index = len(sent)
        sent.append(request)
        if hook:
            hook(index)
        response = answers[index]
        if isinstance(response, int):
            return httpx.Response(response)
        if isinstance(response, Exception):
            raise response
        content = json.dumps(response)
        body = (
            {"content": [{"type": "text", "text": content}]}
            if cfg.provider == "anthropic"
            else {"choices": [{"message": {"content": content}}]}
        )
        return httpx.Response(200, json=body)

    worker = replace(cfg, keys={}, key="synthetic")
    assert work_once(worker, c.app.state.sessions, httpx.MockTransport(respond))
    return len(sent)


def events(c, tid):
    with c.app.state.sessions() as db:
        return db.scalars(select(Trace).where(Trace.task_id == tid).order_by(Trace.seq)).all()


@pytest.mark.parametrize(
    "base,override",
    [
        ("-1", ""),
        (" 0", ""),
        ("00", ""),
        ("2.0", ""),
        ("1000000001", ""),
        ("1e4", ""),
        ("１２", ""),
        ("", "[]"),
        ("", '{"A":"3"}'),
        ("", '{" ":"bad"}'),
        ("", '{"A":null}'),
        ("", '{"A":-1}'),
        ("", '{"A":1,"A":2}'),
        ("", '{"A":true}'),
        ("", '{"A":1.2}'),
        ("", '{"A":1000000001}'),
        ("", '{"A":NaN}'),
        ("", '{"A":Infinity}'),
        ("", '{"\\ud800":2}'),
        ("", '{"A":0'),
        ("", "null"),
        ("", json.dumps({f"key-{i}": 1 for i in range(257)})),
        ("", " " * 32769),
    ],
)
def test_invalid_policy_prevents_start_and_does_not_echo_input(monkeypatch, base, override):
    # Windows refuses to install oversize OS environment values before the parser runs.
    env = {
        "REPOMIND_PROVIDER": "off",
        "REPOMIND_DAILY_CALLS": base,
        "REPOMIND_WORKSPACE_LIMITS": override,
    }
    monkeypatch.setattr("repomind.config.os", SimpleNamespace(environ=env))
    with pytest.raises(RuntimeError, match="^Invalid daily model request limits$"):
        Config.load(worker=True)


@pytest.mark.parametrize("default", ["", "0", "1", "1000000000"])
def test_shared_configuration_parity(monkeypatch, default):
    monkeypatch.setenv("REPOMIND_DEMO", "1")
    monkeypatch.setenv("REPOMIND_PROVIDER", "off")
    monkeypatch.setenv("REPOMIND_DAILY_CALLS", default)
    monkeypatch.setenv("REPOMIND_WORKSPACE_LIMITS", '{"工程 A":5,"North":0}')
    for worker in (False, True):
        cfg = Config.load(worker=worker)
        assert cfg.call_limit("工程 A") == 5
        assert cfg.call_limit("North") == 0
        assert cfg.call_limit("north") == (None if not default else int(default))
        assert "工程 A" not in repr(cfg)


@pytest.mark.parametrize("value", [-1, False, True, 1.5, "0", 1000000001])
def test_direct_configuration_validation(value):
    with pytest.raises(ValueError):
        Config(daily_call_limit=value)
    with pytest.raises(ValueError):
        Config(workspace_call_limits={"North": value})


def test_empty_ledger_is_read_only_and_zero_blocks_only_new_remote_tasks(tmp_path, clock):
    cfg = config(tmp_path, 7, North=0)
    with client(cfg) as c:
        assert c.get(QUOTA).status_code == 401
        body = prepare(c)
        today = remaining(c, 0, 0)
        assert today["day"] == "2028-02-29" and datetime.fromisoformat(today["reset_at"]) == AFTER
        assert remaining(c, 0, 0, REVIEWER) == today
        assert remaining(c, 0, 7, OTHER)["day"] == today["day"]
        denied = submit(c, body)
        assert denied.status_code == 429 and denied.headers["Retry-After"] == "2"
        assert submit(c, dict(body, context_digest="0" * 64)).status_code == 409
        assert submit(c, body, actor=OTHER).status_code == 404
        assert submit(c, body, actor=REVIEWER).status_code == 403
        with c.app.state.sessions() as db:
            for cls in (DailyCalls, Task, TaskCallLimit, Trace):
                assert db.scalar(select(func.count()).select_from(cls)) == 0
        task = ok(submit(c, prepare(c, OTHER), actor=OTHER), 202)
        ok(c.post(TASKS + "/" + task["id"] + "/cancel", headers=auth(OTHER)))
        remaining(c, 0, 7, OTHER)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("limit,expected", [(1, 1), (2, 2), (3, 3), (None, 3)])
def test_budget_per_request_including_repair_and_missing_usage(
    tmp_path, clock, provider, limit, expected
):
    cfg = config(tmp_path, limit, provider)
    with client(cfg) as c:
        body = prepare(c)
        tid = ok(submit(c, body), 202)["id"]
        remaining(c, 0, limit)
        assert run(c, cfg, [PLAN, BAD, EDIT]) == expected
        result = ok(c.get(TASKS + "/" + tid, headers=auth()))
        assert result["usage"] == dict(
            calls=expected, input_tokens=0, output_tokens=0, reported_calls=0
        )
        remaining(c, expected, limit)
        remaining(c, expected, limit, REVIEWER)
        remaining(c, 0, limit, OTHER)
        trail = events(c, tid)
        assert [r.seq for r in trail] == list(range(1, len(trail) + 1))
        assert sum(r.kind == "model" for r in trail) == expected
        if expected < 3:
            assert result["status"] == "failed" and result["diagnosis"]["code"] == "workspace_quota"
            assert not result["diff"] and trail[-1].kind == "failed"
            with c.app.state.sessions() as db:
                assert db.get(TaskFailure, tid).code == "workspace_quota"
            summary = ok(c.get("/api/insights?mode=remote", headers=auth()))
            assert summary["diagnoses"][0]["code"] == "workspace_quota"
        else:
            assert result["status"] == "pending_review"
        if limit is not None:
            # Key replay is possible after exhaustion. Changed input still conflicts.
            assert ok(submit(c, body), 202)["id"] == tid
            assert submit(c, body, key="another-key").status_code == 429
            assert submit(c, prepare(c)).status_code == 409


@pytest.mark.parametrize(
    "first,code",
    [
        (429, "provider_rate_limit"),
        (401, "provider_auth"),
        (httpx.ConnectError("synthetic transport error"), "provider_timeout"),
    ],
)
def test_failed_http_is_counted_and_retry_replay_after_exhaustion(tmp_path, clock, first, code):
    cfg = config(tmp_path, 2)
    with client(cfg) as c:
        body = prepare(c)
        tid = ok(submit(c, body), 202)["id"]
        assert run(c, cfg, [first]) == 1
        url = TASKS + "/" + tid
        assert ok(c.get(url, headers=auth()))["diagnosis"]["code"] == code
        retry = dict(json={"confirm_remote": True}, headers=auth(key="quota-child"))
        child = ok(c.post(url + "/retry", **retry), 202)
        assert run(c, cfg, [PLAN, EDIT]) == 1
        remaining(c, 2, 2)
        assert ok(c.post(url + "/retry", **retry), 202)["id"] == child["id"]
        assert (
            c.post(url + "/retry", json=retry["json"], headers=auth(key="other-child")).status_code
            == 409
        )
        denied = c.post(
            TASKS + "/" + child["id"] + "/retry", json=retry["json"], headers=auth(key="next-child")
        )
        assert denied.status_code == 429
        assert len(ok(c.get(TASKS, headers=auth()))) == 2
        clock.value = AFTER
        third = ok(
            c.post(
                TASKS + "/" + child["id"] + "/retry",
                json=retry["json"],
                headers=auth(key="next-child"),
            ),
            202,
        )
        assert run(c, cfg, [PLAN, EDIT]) == 2
        assert ok(c.get(TASKS + "/" + third["id"], headers=auth()))["status"] == "pending_review"


def test_utc_rollover_in_one_attempt_survives_restart_and_missing_counter(tmp_path, clock):
    cfg = config(tmp_path, 1)
    with client(cfg) as c:
        tid = ok(submit(c, prepare(c)), 202)["id"]

        def midnight(index):
            if index == 0:
                remaining(c, 1, 1)
                clock.value = AFTER
                remaining(c, 0, 1)

        assert run(c, cfg, [PLAN, EDIT], midnight) == 2
        remaining(c, 1, 1)
        recorded = [datetime.fromisoformat(e.at) for e in events(c, tid) if e.kind == "model"]
        assert recorded == [START, AFTER]
        # Simulate a pre-upgrade day: no counters, stale aggregate, actual events available.
        with c.app.state.sessions.begin() as db:
            assert db.scalar(select(func.count()).select_from(DailyCalls)) == 2
            db.execute(delete(DailyCalls))
            db.execute(update(Task).values(usage={"calls": 69}))
    revised = replace(cfg, daily_call_limit=2)
    with client(revised) as c:
        remaining(c, 1, 2)
        remaining(c, 0, 2, OTHER)
        body = prepare(c)
        ok(submit(c, body, key="after-migration"), 202)
        assert run(c, revised, [PLAN, EDIT]) == 1
        remaining(c, 2, 2)
        with c.app.state.sessions() as db:
            assert db.get(DailyCalls, ("North", "2028-03-01")).used == 2
        clock.value += timedelta(days=1)
        remaining(c, 0, 2)


@pytest.mark.parametrize(
    "api_limit,worker_limit,allowed",
    [
        (1, 0, 0),
        (1, None, 1),
        (3, 1, 1),
        (None, 0, 0),
        (None, 2, 2),
        (2, 3, 2),
    ],
)
def test_more_permissive_component_cannot_waive_ceiling(
    tmp_path, clock, api_limit, worker_limit, allowed
):
    cfg = config(tmp_path, api_limit)
    with client(cfg) as c:
        tid = ok(submit(c, prepare(c)), 202)["id"]
        assert run(c, replace(cfg, daily_call_limit=worker_limit), [PLAN, BAD, EDIT]) == allowed
        remaining(c, allowed, api_limit)
        assert (
            ok(c.get(TASKS + "/" + tid, headers=auth()))["diagnosis"]["code"] == "workspace_quota"
        )


def test_unlimited_day_still_metered_and_lower_limit_never_resets_usage(tmp_path, clock):
    cfg = config(tmp_path)
    with client(cfg) as c:
        ok(submit(c, prepare(c)), 202)
        assert run(c, cfg, [PLAN, EDIT]) == 2
        remaining(c, 2, None)
    with client(replace(cfg, daily_call_limit=1)) as restarted:
        remaining(restarted, 2, 1)
        assert submit(restarted, prepare(restarted), key="new-restart").status_code == 429
    with client(replace(cfg, daily_call_limit=3)) as raised:
        remaining(raised, 2, 3)
        assert ok(submit(raised, prepare(raised), key="new-restart"), 202)["status"] == "queued"


def test_demo_session_replay_does_not_touch_remote_ledger(tmp_path, clock):
    cfg = Config(database=f"sqlite:///{tmp_path}/seed.db", embedded=False, daily_call_limit=0)
    with client(cfg) as c:
        assert ok(c.get(QUOTA))["exhausted"]
        sample = ok(c.get(TASKS))[0]
        body = {k: sample[k] for k in ("repo_id", "prompt", "mode")}
        task = ok(c.post(TASKS, json=body, headers={"Idempotency-Key": "sample-demo"}), 202)
        assert run(c, cfg, []) == 0
        assert ok(c.get(TASKS + "/" + task["id"]))["status"] == "pending_review"
        assert ok(c.get(QUOTA))["used"] == 0
        with c.app.state.sessions() as db:
            assert db.scalar(select(func.count()).select_from(DailyCalls)) == 0
