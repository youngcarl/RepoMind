"""A syntactically perfect proposal is not a completed provider response.

Exercise both real worker adapters against in-process envelopes. Rejecting a turn
must stop the graph without losing committed call accounting or reusing a patch.
"""

import json
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import EvidenceReceipt, TaskFailure
from repomind.worker import work_once

DEV = "a" * 32
REVIEW = "r" * 32
WORKER = "fixture-worker-761"
PATH = "billing.py"
SOURCE = "def total(cost):\n    return cost\n"
HIDDEN = "excluded_dept.py"
MARKER = "PRIVATE_RESPONSE_MARKER_761"
EXCLUDED = "OMITTED_SOURCE_413"
STAGES = ("planning", "edit", "repair")
ADAPTERS = ("openai", "anthropic")
DIAGNOSES = {
    "limit": "provider_truncated",
    "refusal": "provider_refused",
    "message_refusal": "provider_refused",
    "tool": "provider_tool",
    "unknown": "provider_protocol",
    "bad_type": "provider_protocol",
}


def envelope(provider, turn, answer, outcome, complete_usage=True):
    """Even a rejected final turn contains a schema-valid plan or replacement."""
    text = json.dumps(answer, ensure_ascii=False)
    if provider == "anthropic":
        reason = {
            "normal": "end_turn",
            "limit": "max_tokens",
            "refusal": "refusal",
            "tool": "tool_use",
            "unknown": MARKER,
            "bad_type": ["end_turn"],
        }[outcome]
        blocks = [dict(type="text", text=text)]
        if outcome == "tool":
            blocks.append(dict(type="tool_use", name=MARKER, id="fake-id", input={}))
        data = dict(
            role="assistant",
            stop_reason=reason,
            content=blocks,
            usage=dict(input_tokens=turn * 17, output_tokens=turn - 1),
        )
    else:
        reason = {
            "normal": "stop",
            "limit": "length",
            "refusal": "content_filter",
            "message_refusal": "stop",
            "tool": "tool_calls",
            "unknown": MARKER,
            "bad_type": ["stop"],
        }[outcome]
        message = dict(role="assistant", content=text)
        if outcome == "message_refusal":
            message["refusal"] = MARKER
        if outcome == "tool":
            message["tool_calls"] = [
                dict(type="function", id="fake-id", function=dict(name=MARKER, arguments="{}"))
            ]
        data = dict(
            choices=[dict(message=message, finish_reason=reason)],
            usage=dict(prompt_tokens=turn * 17, completion_tokens=turn - 1),
        )
    if not complete_usage:
        del data["usage"]["output_tokens" if provider == "anthropic" else "completion_tokens"]
    return httpx.Response(200, json=data)


def make_answer(turn, repair, terminal):
    label = MARKER if terminal else "核对计价逻辑"
    if turn == 1:
        return dict(paths=[PATH], plan=[label])
    after = "return (" if repair and turn == 2 else "return cost + 1"
    return dict(summary=label, edits=[dict(path=PATH, before="return cost", after=after)])


@pytest.fixture
def run(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))

    def exercise(provider, stage, outcome, complete_usage=True):
        cfg = Config(
            database=f"sqlite:///{tmp_path}/flow.db",
            demo=False,
            embedded=False,
            keys={
                DEV: Principal("team", "Ada", "developer"),
                REVIEW: Principal("team", "Ben", "reviewer"),
            },
            provider=provider,
            base_url="https://fixture.invalid",
            model="fixture-model",
            daily_call_limit=10,
        )
        cfg_worker = replace(cfg, key=WORKER, keys={})
        repair = stage == "repair"
        success = outcome == "normal"
        expected = STAGES.index(stage) + 1
        calls = []

        def handle(request):
            payload = json.loads(json.loads(request.content)["messages"][-1]["content"])
            calls.append(payload)
            turn = len(calls)
            assert request.url.host == "fixture.invalid"
            assert request.url.path == (
                "/v1/messages" if provider == "anthropic" else "/chat/completions"
            )
            assert turn <= expected
            terminal = not success and turn == expected
            answer = make_answer(turn, repair, terminal)
            return envelope(
                provider,
                turn,
                answer,
                outcome if terminal else "normal",
                complete_usage=complete_usage or not terminal,
            )

        transport = httpx.MockTransport(handle)
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + DEV}) as c:
            stream = BytesIO()
            with ZipFile(stream, "w") as z:
                z.writestr(PATH, SOURCE)
                z.writestr(HIDDEN, f'from billing import total\nlabel = "{EXCLUDED}"\n')
            repo = (
                c.post("/api/repos", files={"file": ("shop.zip", stream.getvalue())})
                .raise_for_status()
                .json()
            )
            query = dict(
                repo_id=repo["id"],
                prompt="请给 billing.py 的 total 增加一元费用。",
                excluded_paths=[HIDDEN],
            )
            preview = c.post("/api/context/preview", json=query).raise_for_status().json()
            body = dict(query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
            idem = {"Idempotency-Key": "provider-flow-123"}
            tid = c.post("/api/tasks", json=body, headers=idem).raise_for_status().json()["id"]
            url = f"/api/tasks/{tid}"
            sessions = c.app.state.sessions
            assert work_once(cfg_worker, sessions, transport)
            # A repeated UI submission is a receipt replay, never another attempt.
            assert (
                c.post("/api/tasks", json=body, headers=idem).raise_for_status().json()["id"] == tid
            )
            assert not work_once(cfg_worker, sessions, transport)
            assert len(calls) == expected
            assert not any(m in str(calls) for m in (MARKER, HIDDEN, EXCLUDED))
            assert calls[0]["evidence"] == preview["evidence"]
            for edit in calls[1:]:
                assert edit["sources"] == {PATH: SOURCE}
            if repair:
                assert calls[-1]["previous_edits"] == [dict(path=PATH, after="return (")]
                assert calls[-1]["diagnostic"]
            task = c.get(url).raise_for_status().json()
            events = c.get(url + "/events").raise_for_status().json()
            kinds = [e["kind"] for e in events]
            measured = expected - int(not complete_usage)
            assert task["usage"] == dict(
                calls=expected,
                reported_calls=measured,
                input_tokens=sum(17 * n for n in range(1, measured + 1)),
                output_tokens=sum(range(measured)),
            )
            assert c.get("/api/quota").raise_for_status().json()["used"] == expected
            assert kinds.count("model") == kinds.count("usage") == expected
            assert kinds.count("repair") == int(repair)
            assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
            assert c.get(url + "/snapshot").raise_for_status().json() == dict(
                repo=None, derivation=None
            )
            with sessions() as db:
                receipt = db.get(EvidenceReceipt, tid)
                assert [f["stage"] for f in receipt.frames] == list(STAGES[:expected])
                assert [f["seq"] for f in receipt.frames] == [
                    e["seq"] for e in events if e["kind"] == "model"
                ]
                assert receipt.patch_sha256 == (
                    sha256(task["diff"].encode()).hexdigest() if success else None
                )
                failure = db.get(TaskFailure, tid)
                assert (failure.code if failure else None) == (
                    None if success else DIAGNOSES[outcome]
                )
                stored = str(receipt.frames)

            if not success:
                assert task["status"] == "failed" and task["error"]
                assert task["diagnosis"]["code"] == DIAGNOSES[outcome]
                assert task["diagnosis"]["stage"] == stage
                assert task["diagnosis"]["title"] and task["diagnosis"]["action"]
                assert task["review"] is None and not task["diff"] and not task["summary"]
                assert kinds[-1] == "failed" and "ready" not in kinds
                assert kinds.count("plan") == int(expected > 1)
                assert kinds.count("proposal") == kinds.count("verification") == int(repair)
                if repair:
                    # Prior syntax failures remain visible, but must not win diagnosis.
                    assert any(
                        k["status"] == "failed" and k["name"] == "Python 语法"
                        for k in task["checks"]
                    )
                assert (
                    c.post(
                        url + "/review",
                        json={"decision": "approve", "comment": "不应进入审批"},
                        headers={"Authorization": "Bearer " + REVIEW},
                    ).status_code
                    == 409
                )
                for suffix in ("/evidence", "/references", "/dependencies", "/patch", "/handoff"):
                    assert c.get(url + suffix).status_code == 409
            else:
                assert task["status"] == "pending_review" and task["diagnosis"] is None
                assert kinds[-1] == "ready" and "failed" not in kinds
                assert kinds.count("proposal") == kinds.count("verification") == expected - 1
                assert "+    return cost + 1" in task["diff"]
                assert (
                    c.get(url + "/evidence").raise_for_status().json()["attempts"] == expected - 1
                )

            exposed = str((task, events, stored, caplog.text))
            assert all(token not in exposed for token in (MARKER, EXCLUDED, WORKER))

    return exercise


@pytest.mark.parametrize(
    "provider,outcome",
    [
        (provider, outcome)
        for provider in ADAPTERS
        for outcome in DIAGNOSES
        if outcome != "message_refusal" or provider == "openai"
    ],
)
@pytest.mark.parametrize("stage", STAGES)
def test_explicit_terminal_response_never_advances_to_next_stage(run, provider, stage, outcome):
    run(provider, stage, outcome)


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize("stage", ["edit", "repair"])
def test_completed_response_still_supports_normal_review_and_repair(run, provider, stage):
    run(provider, stage, "normal")


@pytest.mark.parametrize("provider", ADAPTERS)
def test_missing_final_output_measurement_never_credits_a_partial_token_pair(run, provider):
    run(provider, "repair", "limit", complete_usage=False)
