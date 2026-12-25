"""The scoped runner can request a repair without disclosing tests or bypassing review."""

import io
import json
import zipfile
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.flow import FlowError, _check_candidate
from repomind.handoff_check import verify
from repomind.worker import work_once


def configuration(tmp_path):
    return Config(
        database=f"sqlite:///{tmp_path}/run.db",
        demo=False,
        embedded=False,
        keys={
            "a" * 32: Principal("test", "dev", "developer"),
            "b" * 32: Principal("test", "review", "reviewer"),
        },
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="fixture-model",
        oss_benchmark=True,
        daily_call_limit=3,
    )


def test_callback_unexpected_output_fails_closed(tmp_path):
    cfg = configuration(tmp_path)
    assert replace(cfg, oss_benchmark=False).route_id != cfg.route_id
    with pytest.raises(ValueError):
        replace(cfg, base_url="https://fixture.invalid")
    with pytest.raises(FlowError) as err:
        _check_candidate(lambda patch: "private-output", "example")
    assert "private-output" not in str(err.value)


@pytest.mark.parametrize("result", ["passed", "failed"])
def test_wide_pin_and_one_repair(tmp_path, result):
    cfg = configuration(tmp_path)
    before = "return cost"
    path = "src/bill.py"
    text = "# notes\n" * 1700 + "def total(cost):\n    return cost\n" + "# footer\n" * 450
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(path, text)
    calls = []
    trials = []

    def on_request(req):
        assert req.url.host == "api.openai.com" and req.url.path == "/v1/chat/completions"
        body = json.loads(req.content)
        assert body["store"] is False and body["response_format"] == {"type": "json_object"}
        user = json.loads(body["messages"][-1]["content"])
        calls.append(user)
        if len(calls) == 1:
            response = {"paths": [path], "plan": ["adjust fee"]}
        else:
            assert user["sources"][path] == text
            if len(calls) == 3:
                assert "independent behavioral check" in user["diagnostic"]
                assert "private-output" not in str(user)
            response = {
                "summary": "computed fee",
                "edits": [dict(path=path, before=before, after=before + f" + {len(calls)}")],
            }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(response)}}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10},
            },
        )

    def verifier(patch):
        trials.append(patch)
        return "independent" if len(trials) == 1 or result == "failed" else None

    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + "a" * 32}) as api:
        repo = (
            api.post("/api/repos", files={"file": ("fixture.zip", archive.getvalue())})
            .raise_for_status()
            .json()
        )
        q = dict(
            repo_id=repo["id"],
            prompt="Adjust total in bill",
            pinned_paths=[path],
            excluded_paths=[],
        )
        prev = api.post("/api/context/preview", json=q).raise_for_status().json()
        assert prev["limits"]["single_pin"] == 26000 and prev["pinned_windows"][0]["text"] == text
        body = dict(**q, mode="remote", confirm_remote=True, context_digest=prev["digest"])
        task = (
            api.post("/api/tasks", json=body, headers={"Idempotency-Key": "oss-unit-1234"})
            .raise_for_status()
            .json()
        )
        url = "/api/tasks/" + task["id"]
        assert work_once(
            replace(cfg, key="fixture", keys={}),
            api.app.state.sessions,
            httpx.MockTransport(on_request),
            candidate_check=verifier,
        )
        row = api.get(url).json()
        assert len(trials) == 2 and len(calls) == 3
        assert row["diff"] == trials[-1]
        if result == "failed":
            assert row["status"] == "failed"
            assert api.get(url + "/handoff").status_code == 409
            return
        assert row["status"] == "pending_review"
        assert api.get(url + "/evidence").raise_for_status().json()["status"] == "recorded"
        api.post(
            url + "/review",
            json={"decision": "approve", "comment": "fixture reviewed"},
            headers={"Authorization": "Bearer " + "b" * 32},
        ).raise_for_status()
        z = api.get(url + "/handoff").raise_for_status().content
        assert verify(z, expected={"context": prev["digest"]})["ok"]
