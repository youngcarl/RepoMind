"""Offline worker tests for the single, explicitly metered edit regeneration."""

import io
import json
import zipfile
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.handoff_check import verify
from repomind.worker import work_once

PATH = "bill.py"
SOURCE = "def total(cost):\n    return cost\n"
PRIVATE = "discarded-response-marker"
PLAN = ["adjust total"]
DEV, REVIEW = "a" * 32, "b" * 32


@pytest.fixture
def run(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))

    def exercise(case, *, model="gpt-5.4", benchmark=True):
        cfg = Config(
            database=f"sqlite:///{tmp_path}/run.db",
            demo=False,
            embedded=False,
            keys={
                DEV: Principal("team", "dev", "developer"),
                REVIEW: Principal("team", "review", "reviewer"),
            },
            provider="openai",
            base_url="https://api.openai.com/v1",
            model=model,
            oss_benchmark=benchmark,
            daily_call_limit=3,
        )
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(PATH, SOURCE)
        calls, trials = [], []

        def handle(request):
            calls.append(json.loads(request.content))
            turn = len(calls)
            assert turn <= 3
            reason = "stop"
            usage = {"prompt_tokens": 5 * turn, "completion_tokens": [4, 7200, 12][turn - 1]}
            if turn == 1:
                answer = {"paths": [PATH], "plan": PLAN}
                if case == "planning":
                    reason = "length"
            else:
                if turn == 2 and case in ("read", "write", "connect"):
                    raise {
                        "read": httpx.ReadTimeout,
                        "write": httpx.WriteError,
                        "connect": httpx.ConnectError,
                    }[case](PRIVATE)
                if turn == 2 and case == "rate-limit":
                    return httpx.Response(429, text=PRIVATE)
                if turn == 2 and case == "missing-usage":
                    del usage["completion_tokens"]
                if turn == 2 and case != "ordinary":
                    reason = {"refused": "content_filter", "protocol": "unknown"}.get(
                        case, "length"
                    )
                if turn == 3 and case == "twice":
                    reason = "length"
                invalid = (turn == 3 and case == "invalid") or (turn == 2 and case == "ordinary")
                after = "return (" if invalid else "return cost + 1"
                answer = {
                    "summary": PRIVATE if reason != "stop" else "Add one",
                    "edits": [{"path": PATH, "before": "return cost", "after": after}],
                }
            message = {"content": json.dumps(answer)}
            return httpx.Response(
                200,
                json={"choices": [{"finish_reason": reason, "message": message}], "usage": usage},
            )

        def checker(patch):
            trials.append(patch)
            return "independent" if case == "rejected" else None

        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + DEV}) as api:
            repo = api.post("/api/repos", files={"file": ("src.zip", archive.getvalue())})
            query = dict(repo_id=repo.raise_for_status().json()["id"], prompt="Add one to total.")
            scope = api.post("/api/context/preview", json=query).raise_for_status().json()
            body = dict(query, mode="remote", confirm_remote=True, context_digest=scope["digest"])
            created = api.post("/api/tasks", json=body, headers={"Idempotency-Key": "oss-limit"})
            url = "/api/tasks/" + created.raise_for_status().json()["id"]
            assert work_once(
                replace(cfg, key="fixture", keys={}),
                api.app.state.sessions,
                httpx.MockTransport(handle),
                candidate_check=checker if benchmark else None,
            )
            task = api.get(url).raise_for_status().json()
            events = api.get(url + "/events").raise_for_status().json()
            audit = api.get(url + "/attempts").raise_for_status().json()
            assert audit["status"] == "recorded"
            stages = audit["attempts"]
            assert [s["stage"] for s in stages] == ["planning", "edit", "repair"][: len(calls)]
            assert [s["seq"] for s in stages] == [e["seq"] for e in events if e["kind"] == "model"]
            assert task["usage"]["calls"] == len(calls) == api.get("/api/quota").json()["used"]
            assert PRIVATE not in str((task, calls, trials, events, audit, caplog.text))
            if task["status"] == "pending_review":
                evidence = api.get(url + "/evidence").raise_for_status().json()
                assert evidence["status"] == "recorded" and evidence["attempts"] == 2
                api.post(
                    url + "/review",
                    json={"decision": "approve", "comment": "fixture checked"},
                    headers={"Authorization": "Bearer " + REVIEW},
                ).raise_for_status()
                bundle = api.get(url + "/handoff").raise_for_status().content
                assert verify(bundle, expected={"context": scope["digest"]})["ok"]
                with zipfile.ZipFile(io.BytesIO(bundle)) as z:
                    assert all(PRIVATE.encode() not in z.read(name) for name in z.namelist())
            else:
                assert api.get(url + "/handoff").status_code == 409
            return task, calls, trials, [e["kind"] for e in events], stages

    return exercise


@pytest.mark.parametrize("case", ["success", "twice", "invalid", "rejected"])
def test_regenerate_once_from_original_sources(run, case):
    task, calls, trials, kinds, stages = run(case)
    assert [body["reasoning_effort"] for body in calls] == ["low", "medium", "low"]
    assert [body["max_completion_tokens"] for body in calls] == [3600, 7200, 7200]
    original, repair = [json.loads(body["messages"][-1]["content"]) for body in calls[1:]]
    assert original["sources"] == {PATH: SOURCE} and original["plan"] == PLAN
    assert repair == {**original, "diagnostic": repair["diagnostic"], "previous_edits": []}
    assert repair["diagnostic"].isascii() and "complete" in repair["diagnostic"]
    assert stages[1]["spans"] == stages[2]["spans"]
    assert kinds.count("model") == kinds.count("usage") == 3
    assert kinds.count("repair") == 1
    assert kinds.count("proposal") == kinds.count("verification") == int(case != "twice")
    assert task["usage"] == {
        "calls": 3,
        "reported_calls": 3,
        "input_tokens": 30,
        "output_tokens": 7216,
    }
    assert len(trials) == int(case in ("success", "rejected"))
    if case == "success":
        assert kinds[-1] == "ready" and task["status"] == "pending_review"
        assert task["diff"] == trials[0] and "+    return cost + 1" in task["diff"]
    else:
        assert kinds[-1] == "failed" and task["status"] == "failed"
        if case == "twice":
            assert task["diagnosis"]["stage"] == "repair" and not task["diff"]
        else:
            assert any(c["status"] == "failed" for c in task["checks"])


@pytest.mark.parametrize(
    "case",
    [
        "planning",
        "missing-usage",
        "refused",
        "protocol",
        "read",
        "write",
        "connect",
        "rate-limit",
        "other-model",
        "non-benchmark",
    ],
)
def test_other_failures_or_routes_do_not_regenerate(run, case):
    model = "gpt-4.1-mini" if case == "other-model" else "gpt-5.4"
    task, calls, trials, kinds, _ = run(case, model=model, benchmark=case != "non-benchmark")
    assert len(calls) == (1 if case == "planning" else 2)
    assert not trials and "repair" not in kinds and "proposal" not in kinds
    assert task["status"] == "failed" and not task["diff"]
    if case in ("missing-usage", "other-model", "non-benchmark", "planning"):
        assert task["diagnosis"]["code"] == "provider_truncated"
        assert task["diagnosis"]["stage"] == ("planning" if case == "planning" else "edit")


def test_regular_syntax_repair_retains_medium_effort_and_previous_edits(run):
    task, calls, _, kinds, _ = run("ordinary")
    assert task["status"] == "pending_review" and kinds.count("verification") == 2
    assert calls[-1]["reasoning_effort"] == "medium"
    payload = json.loads(calls[-1]["messages"][-1]["content"])
    assert payload["previous_edits"] == [{"path": PATH, "after": "return ("}]
