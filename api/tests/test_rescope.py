"""A narrower submission after a budget stop is a fresh grant, not a retry."""

import json
from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.store import BudgetStop, TaskPins, TaskScope
from repomind.worker import work_once

from api.tests import test_budget_stop as stop
from api.tests import test_payload_rehearsal as sample

TASKS = "/api/tasks"
ALPHA, BETA, GAMMA = sample.PATHS
KEY = {"Idempotency-Key": "fresh-reduced-scope"}
PROMPT = "只修改 beta.md 的标题，参考 gamma.md 的边界。"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


def read(c, path):
    return c.get(path).raise_for_status().json()


def history(c, tid):
    return tuple(
        read(c, f"{TASKS}/{tid}" + suffix) for suffix in ("", "/context", "/events", "/attempts")
    )


@contextmanager
def stopped(tmp_path, monkeypatch, provider="openai", minimum=48001, remaining=2):
    charged = 1 if minimum > 48000 else 2
    cfg = replace(stop.config(tmp_path, provider), daily_call_limit=charged + remaining)
    with TestClient(create_app(cfg), headers=stop.auth(sample.DEV)) as c:
        tid, budget = stop.execute(c, cfg, monkeypatch, minimum, sample.SHORT)
        task, scope, _, attempts = history(c, tid)
        assert task["status"] == "failed" and not task["diff"]
        assert task["diagnosis"]["budget"] == budget
        assert task["diagnosis"]["stage"] == ("edit" if charged == 1 else "repair")
        assert scope["digest"] == task["context_digest"] == attempts["context_digest"]
        assert scope["pinned_paths"] == [ALPHA, BETA] and scope["excluded_paths"] == [sample.HIDDEN]
        assert read(c, "/api/quota")["remaining"] == remaining
        yield c, cfg, tid


def trial(c, query):
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    signed = dict(query, context_digest=preview["digest"])
    result = c.post("/api/context/rehearsal", json=signed).raise_for_status().json()
    assert result["digest"] == preview["digest"]
    return signed, preview, result["baseline"]["payload"]


def narrow(c, original):
    task, scope, _, _ = original
    prior = dict(
        repo_id=task["repo_id"],
        prompt=task["prompt"],
        excluded_paths=scope["excluded_paths"],
        pinned_paths=scope["pinned_paths"],
    )
    old, old_view, was = trial(c, prior)
    assert old_view == scope and old["context_digest"] == task["context_digest"]
    signed, preview, now = trial(
        c,
        dict(
            prior,
            prompt=PROMPT,
            excluded_paths=sorted([*scope["excluded_paths"], ALPHA]),
            pinned_paths=[BETA],
        ),
    )
    assert signed["context_digest"] != task["context_digest"]
    assert preview["revision"] == scope["revision"]
    assert preview["pinned_paths"] == [BETA] and set(preview["inventory"]) == {BETA, GAMMA}
    assert was["state"] in ("over", "depends") and now["state"] == "fits"
    assert now["edit_max"] <= 48000 and now["source_json"] < was["source_json"]
    return dict(signed, mode="remote", confirm_remote=True), preview, now


def enqueue(c, body):
    result = c.post(TASKS, headers=KEY, json=body)
    assert result.status_code == 202, result.text
    task = result.json()
    assert task["context_digest"] == body["context_digest"]
    assert not task["retry_of"] and not task.get("revision_of")
    return task


def execute(c, cfg):
    sent = []

    def respond(request):
        assert request.url.host == "fixture.invalid"
        raw = json.loads(request.content)["messages"][-1]["content"]
        assert len(raw) <= 48000
        assert all(
            name not in raw
            for name in (
                sample.HIDDEN,
                ALPHA,
                "EXCLUDED_RECORD_MUST_NOT_LEAK",
                "TRUNCATED_PRIVATE_TAIL",
                "missing_anchor",
            )
        )
        payload = json.loads(raw)
        sent.append(payload)
        assert payload["task"] == PROMPT and "previous_edits" not in payload
        if len(sent) == 1:
            assert set(payload["inventory"]) == {BETA, GAMMA}
            assert payload["pinned_paths"] == [BETA]
            answer = dict(paths=[BETA, GAMMA], plan=sample.SHORT)
        else:
            assert len(sent) == 2 and set(payload["sources"]) == {BETA, GAMMA}
            answer = dict(
                summary="修订规则标题",
                edits=[dict(path=BETA, before="# beta.md", after="# 结算规则 beta")],
            )
        text = sample.encode(answer)
        if cfg.provider == "anthropic":
            return httpx.Response(
                200,
                json=dict(
                    content=[dict(type="text", text=text)],
                    stop_reason="end_turn",
                    usage=dict(input_tokens=13, output_tokens=2),
                ),
            )
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(message=dict(content=text), finish_reason="stop")],
                usage=dict(prompt_tokens=13, completion_tokens=2),
            ),
        )

    worker = replace(cfg, keys={}, key=sample.WORKER)
    transport = httpx.MockTransport(respond)
    assert work_once(worker, c.app.state.sessions, transport)
    assert not work_once(worker, c.app.state.sessions, transport)
    return sent


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("minimum", [48001, 47000], ids=["edit", "repair"])
def test_new_grant_required_then_independent_work_reaches_review(
    tmp_path, monkeypatch, provider, minimum
):
    with stopped(tmp_path, monkeypatch, provider, minimum) as (c, cfg, tid):
        original = history(c, tid)
        old = original[0]
        old_calls = old["usage"]["calls"]
        body, preview, budget = narrow(c, original)
        for invalid, status in (
            ({k: v for k, v in body.items() if k != "confirm_remote"}, 422),
            (dict(body, confirm_remote=False), 422),
            (dict(body, context_digest=old["context_digest"]), 409),
            (dict(body, excluded_paths=[sample.HIDDEN]), 409),
            (dict(body, pinned_paths=[]), 409),
        ):
            assert c.post(TASKS, headers=KEY, json=invalid).status_code == status
        # The original retry endpoint must not accept this replacement selection.
        assert c.post(f"{TASKS}/{tid}/retry", headers=KEY, json=body).status_code == 422
        for actor, status in ((stop.PEER, 409), (stop.REVIEWER, 403), (stop.OTHER, 404)):
            assert (
                c.post(TASKS, headers={**KEY, **stop.auth(actor)}, json=body).status_code == status
            )
        assert c.get(f"{TASKS}/{tid}/context", headers=stop.auth(stop.OTHER)).status_code == 404
        assert read(c, TASKS) == [old] and read(c, "/api/quota")["used"] == old_calls
        new = enqueue(c, body)
        assert new["id"] != tid and new["repo_id"] == old["repo_id"]
        assert enqueue(c, body) == new
        assert read(c, "/api/quota")["used"] == old_calls

        sent = execute(c, cfg)
        assert len(sent) == 2 and len(sample.encode(sent[1])) == budget["edit_min"]
        candidate, scope, events, attempts = history(c, new["id"])
        assert candidate["status"] == "pending_review" and candidate["review"] is None
        assert "+# 结算规则 beta" in candidate["diff"] and ALPHA not in candidate["diff"]
        assert candidate["usage"] == dict(
            calls=2, reported_calls=2, input_tokens=26, output_tokens=4
        )
        assert scope == preview and attempts["context_digest"] == preview["digest"]
        assert [r["stage"] for r in attempts["attempts"]] == ["planning", "edit"]
        assert {s["path"] for r in attempts["attempts"] for s in r["spans"]} == {BETA, GAMMA}
        assert sum(e["kind"] == "model" for e in events) == 2
        assert enqueue(c, body) == candidate  # replay still works after quota exhaustion
        assert (
            c.post(TASKS, headers={"Idempotency-Key": "new-distinct-task"}, json=body).status_code
            == 429
        )
        assert len(read(c, TASKS)) == 2 and history(c, tid) == original
        assert read(c, "/api/quota")["used"] == old_calls + 2
        with c.app.state.sessions() as db:
            assert db.get(TaskPins, tid).pinned_paths == [ALPHA, BETA]
            assert db.get(TaskPins, new["id"]).pinned_paths == [BETA]
            assert db.get(TaskScope, new["id"]).excluded_paths == body["excluded_paths"]
            assert db.get(BudgetStop, new["id"]) is None


@pytest.mark.parametrize("remaining", [0, 1])
def test_rehearsal_does_not_replenish_or_reserve_calls(tmp_path, monkeypatch, remaining):
    with stopped(tmp_path, monkeypatch, remaining=remaining) as (c, cfg, tid):
        original = history(c, tid)
        body, _, _ = narrow(c, original)
        assert read(c, "/api/quota")["remaining"] == remaining
        if not remaining:
            assert c.post(TASKS, headers=KEY, json=body).status_code == 429
            assert read(c, TASKS) == [original[0]]
        else:
            queued = enqueue(c, body)
            assert len(execute(c, cfg)) == 1
            failed, _, _, attempts = history(c, queued["id"])
            assert failed["diagnosis"]["code"] == "workspace_quota" and not failed["diff"]
            assert [r["stage"] for r in attempts["attempts"]] == ["planning"]
            assert enqueue(c, body) == failed
        assert read(c, "/api/quota")["used"] == 1 + remaining
        assert history(c, tid) == original


def test_legacy_measurement_loss_keeps_scope_but_missing_scope_is_not_invented(
    tmp_path, monkeypatch
):
    with stopped(tmp_path, monkeypatch) as (c, _, tid):
        original = history(c, tid)
        with c.app.state.sessions.begin() as db:
            db.delete(db.get(BudgetStop, tid))
        legacy = history(c, tid)
        assert legacy[1:] == original[1:]
        assert set(legacy[0]["diagnosis"]) == {"code", "title", "action"}
        narrow(c, legacy)
        with c.app.state.sessions.begin() as db:
            assert db.get(BudgetStop, tid) is None
            db.delete(db.get(TaskScope, tid))
        result = c.get(f"{TASKS}/{tid}/context")
        assert result.status_code == 409 and sample.MARKER not in result.text
        assert len(read(c, TASKS)) == 1 and read(c, "/api/quota")["used"] == 1
