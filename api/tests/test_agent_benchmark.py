"""Protocol regression invariants. These results do not measure model performance."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from scripts import eval_agent
from scripts.agentbench import oracle, protocol, runner
from scripts.agentbench.cases import CASES


def _matrix():
    return {
        label: dict(visible=3, visible_failed=0, hidden=4, hidden_failed=failed)
        for label, failed in (("baseline", 2), ("gold", 0), ("near_miss", 1))
    }


@pytest.mark.parametrize(
    "label,field,value",
    [
        ("baseline", "hidden_failed", 0),
        ("near_miss", "hidden_failed", 0),
        ("gold", "hidden_failed", 1),
        ("gold", "visible_failed", 1),
        ("gold", "hidden", True),
        ("near_miss", "hidden", 0),
        ("gold", "visible", 1),
        ("baseline", "visible_failed", -1),
        ("baseline", "hidden_failed", 9),
        ("near_miss", "unreported", False),
    ],
)
def test_behavior_oracle_fails_closed(label, field, value):
    matrix = _matrix()
    assert runner.oracle_valid(matrix)
    matrix[label][field] = value
    assert not runner.oracle_valid(matrix)
    assert not runner.oracle_valid({})
    assert not runner.oracle_valid(None)


def test_no_live_or_unrecognized_modes(tmp_path, monkeypatch):
    monkeypatch.delenv("REPOMIND_VERIFY_SAMPLE", raising=False)
    with pytest.raises(ValueError):
        runner.evaluate(tmp_path, adapter="live")
    with pytest.raises(RuntimeError, match="REPOMIND_VERIFY_SAMPLE"):
        runner.evaluate(tmp_path, with_oracle=True)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def offline(monkeypatch):
    # Any HTTP that missed the fixed transport is a test failure, even if the task swallows it.
    escapes = []

    def blocked(*args, **kwargs):
        escapes.append(1)
        raise AssertionError("unexpected live request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setenv("REPOMIND_PROVIDER", "not-a-provider")
    monkeypatch.setenv("REPOMIND_API_KEY", "not-for-use")
    monkeypatch.setenv("REPOMIND_DATABASE", "invalid-url")
    monkeypatch.setenv("REPOMIND_BASE_URL", "https://other.invalid")
    yield
    assert not escapes


@pytest.mark.parametrize("adapter", protocol.ADAPTERS)
def test_transport_end_to_end_and_no_repository_disclosure(adapter, tmp_path, offline):
    result = runner.evaluate(tmp_path, adapter=adapter)
    assert result["passed"], [
        (r["scenario"], r["issues"]) for c in result["cases"] for r in c["runs"] if not r["matched"]
    ]
    stats = result["summary"]
    assert result["adapter"] == adapter and result["mode"] == "fixture"
    assert len(result["dataset_sha256"]) == 64
    assert stats["cases"] == 5 and stats["runs"] == stats["matched"] == 30
    assert stats["calls"] == 55 and stats["repaired"] == 5
    assert stats["handoffs"] == 10 and stats["semantic_misses"] is None
    assert stats["retrieved_at_3"] >= 3
    assert not list(tmp_path.iterdir())
    raw = json.dumps(result, ensure_ascii=False)
    assert "not-for-use" not in raw and "fixture-only" not in raw
    for case, row in zip(CASES, result["cases"], strict=True):
        assert case.prompt not in raw
        assert case.hidden not in raw and case.files[case.target] not in raw
        assert row["oracle"] is None
        by_name = {r["scenario"]: r for r in row["runs"]}
        assert set(by_name) == set(protocol.SCENARIOS)
        assert by_name["near_miss"]["status"] == "pending_review"
        assert by_name["near_miss"]["hidden_passed"] is None
        assert by_name["near_miss"]["handoff"] is False
        assert by_name["direct"]["handoff"] and by_name["repair"]["handoff"]
        assert by_name["repair"]["events"].count("verification") == 2
        assert by_name["out_of_scope"]["diagnosis"] == "edit_scope"
        assert by_name["malformed"]["diagnosis"] == "provider_protocol"
        assert by_name["rate_limit"]["diagnosis"] == "provider_rate_limit"


def test_invalid_behavior_prevents_approval_and_rejects_missing_oracle(
    tmp_path, monkeypatch, offline
):
    monkeypatch.setattr(runner, "CASES", CASES[:1])
    monkeypatch.setenv("REPOMIND_VERIFY_SAMPLE", "1")
    matrix = _matrix()
    monkeypatch.setattr(oracle, "run_oracle", lambda _: matrix)
    valid = runner.evaluate(tmp_path, with_oracle=True)
    assert valid["passed"] and valid["summary"]["semantic_misses"] == 1
    assert valid["summary"]["handoffs"] == 2
    matrix["gold"]["hidden_failed"] = 1
    invalid = runner.evaluate(tmp_path, with_oracle=True)
    assert not invalid["passed"] and invalid["summary"]["handoffs"] == 0
    assert all("oracle" in r["issues"] for r in invalid["cases"][0]["runs"])
    monkeypatch.setattr(oracle, "run_oracle", lambda _: None)
    with pytest.raises(RuntimeError):
        runner.evaluate(tmp_path, with_oracle=True)


def test_wrong_but_plausible_patch_breaks_contract_and_cannot_be_approved(
    tmp_path, monkeypatch, offline
):
    monkeypatch.setattr(runner, "CASES", CASES[:1])
    real = protocol.Replay.__call__

    def swap(self, request):
        response = real(self, request)
        if self.scenario == "direct" and self.calls == 2:
            body = response.json()
            msg = body["choices"][0]["message"]
            proposal = json.loads(msg["content"])
            proposal["edits"][0]["after"] = self.case.near_miss
            msg["content"] = json.dumps(proposal)
            return httpx.Response(200, json=body)
        return response

    monkeypatch.setattr(protocol.Replay, "__call__", swap)
    result = runner.evaluate(tmp_path)
    direct = result["cases"][0]["runs"][0]
    assert not result["passed"] and result["summary"]["matched"] == 5
    assert direct["patch"] == "near_miss" and direct["issues"] == ["patch"]
    assert direct["status"] == "pending_review" and not direct["handoff"]


def test_heldout_code_and_bad_routes_detected():
    case = CASES[0]
    replay = protocol.Replay(case, "direct", "openai")
    request = httpx.Request(
        "POST",
        "https://other.invalid",
        json={
            "model": protocol.MODEL,
            "max_tokens": 8,
            "messages": [
                {"role": "system", "content": "fixture"},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "task": case.prompt,
                            "inventory": [],
                            "evidence": [],
                            "unexpected": [{"data": case.hidden}],
                        }
                    ),
                },
            ],
        },
    )
    replay(request)
    assert {"route", "held_out", "plan_fields", "inventory", "auth_adapter"} <= set(replay.issues)


def test_git_rejects_invalid_patch_and_never_modifies_checkout(tmp_path):
    assert runner._patch_label(CASES[0], "malformed", tmp_path) == "other"
    assert not list(tmp_path.iterdir())


def test_cli_json_exports_and_failure_codes(tmp_path, monkeypatch, capsys, offline):
    monkeypatch.setattr(runner, "CASES", CASES[:1])
    monkeypatch.setattr(eval_agent, "ROOT", tmp_path)
    out = tmp_path / "离线报告"
    assert eval_agent.main(["--json", "--out-dir", str(out)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == json.loads((out / "agentbench-openai.json").read_text("utf8"))
    expected = (out / "agentbench-openai.html").read_text("utf8")
    assert "RepoMind" in expected
    assert sorted(f.suffix for f in out.iterdir()) == [".html", ".json"]
    data["passed"] = False
    monkeypatch.setattr(eval_agent, "evaluate", lambda *a, **kw: data)
    assert eval_agent.main([]) == 1

    def missing(*a, **kw):
        raise RuntimeError("Docker 不可用")

    monkeypatch.setattr(eval_agent, "evaluate", missing)
    assert eval_agent.main(["--oracle"]) == 2
    assert "Docker 不可用" in capsys.readouterr().err


def test_static_report_includes_dataset_id_and_all_rows():
    snapshot = Path(__file__).resolve().parents[2] / "web/public/agentbench-openai.html"
    html = snapshot.read_text(encoding="utf8")
    assert runner.dataset_digest()[:16] in html
    assert html.count('id="run-') == len(CASES) * len(protocol.SCENARIOS)
    assert '<table class="oracle"' in html and "<script" not in html


def test_cli_uses_utf8_for_redirected_output_on_legacy_code_pages():
    command = [sys.executable, str(Path(eval_agent.__file__).resolve()), "--help"]
    result = subprocess.run(
        command,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        timeout=30,
        capture_output=True,
        check=True,
    )
    assert "内置合成协议基准" in result.stdout.decode("utf-8")


def test_atomic_publish_handles_failed_overwrite(tmp_path, monkeypatch):
    output = Path(tmp_path, "report.json")
    output.write_text("old", encoding="utf8")

    def denied(*args):
        raise OSError("denied")

    monkeypatch.setattr(eval_agent.os, "replace", denied)
    with pytest.raises(OSError):
        eval_agent._write(output, "new")
    assert output.read_text("utf8") == "old"
    assert list(tmp_path.iterdir()) == [output]
