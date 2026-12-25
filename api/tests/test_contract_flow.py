"""End-to-end LangGraph contract route with isolated in-memory transport and executor."""

import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from repomind import (
    context_scope,
    contract_trials,
    evidence,
    execution_trials,
    flow,
    inference_budget,
    provider,
    sandbox,
    snapshots,
    wire,
)
from repomind.config import Config

CFG = Config(
    demo=False,
    provider="openai",
    model="gpt-6.2-sol",
    base_url="https://api.openai.com/v1",
    key="offline-fixture",
    oss_benchmark=True,
    sol_grounded=True,
    sol_screen=True,
    sol_execute=True,
    sol_challenge=True,
    sol_contract=True,
)
SCRIPTS = {
    "reproduction": "from quota import under_limit\nsealed_red = under_limit(5)\nassert sealed_red is True",
    "boundary": "from quota import under_limit\nassert under_limit(5.01) is False",
    "preservation": "from quota import under_limit\nobserved = under_limit(2)\nassert observed is True",
    "transfer": "from client import accepts\nsealed_link = accepts(5)\nassert sealed_link == 'ok'",
    "compatibility": "from client import accepts\nassert [accepts(1),accepts(6)] == ['ok','no']",
}
BASE = ("assertion", "pass", "pass", "assertion", "pass")
GREEN = ("pass",) * 5
HASH = "d" * 64
PRIMARY = "def under_limit(x):\n    return x < 5\n"
CONSUMER = (
    "from quota import under_limit\n"
    + "".join(f"# padding {i:04d} 中文\n" for i in range(480))
    + "def accepts(x):\n    return 'ok' if under_limit(x) else 'no'\n"
    + "# trailing context\n" * 370
)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def block(*args, **kwargs):
        pytest.fail("expected MockTransport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block)


def prepare(cfg=CFG, primary=PRIMARY):
    files = {
        "quota.py": primary,
        "client.py": CONSUMER,
        "hidden.py": "from quota import under_limit\nhidden_marker = under_limit(5)\n",
    }
    repo = SimpleNamespace(
        id="repo", sample=False, workspace="w", files=files, revision=snapshots.digest(files)
    )
    task = SimpleNamespace(
        mode="remote",
        id="flow",
        repo_id=repo.id,
        workspace="w",
        requested_by="actor",
        prompt="Focus: under_limit\nInclude the limit in under_limit; preserve the return type.",
        model=cfg.model,
        route_id=cfg.route_id,
    )
    scope = dict(provider=cfg.provider, pinned_paths=["quota.py"], excluded_paths=["hidden.py"])
    prepared = context_scope.prepare(
        files=files,
        revision=repo.revision,
        repo_id=repo.id,
        workspace=task.workspace,
        actor=task.requested_by,
        prompt=task.prompt,
        model=task.model,
        route_id=task.route_id,
        **scope,
    )
    task.scope = SimpleNamespace(task_id=task.id, digest=prepared.preview["digest"], **scope)
    return task, repo, prepared


def proposal(after):
    return dict(
        summary="synthetic", edits=[dict(path="quota.py", before="return x < 5", after=after)]
    )


class Trial:
    def __init__(self):
        self.answers = [
            dict(SCRIPTS),
            dict(primary=proposal("return int(x <= 5)"), alternative=proposal("return x <= 5")),
            dict(
                primary=proposal("return not x > 5"), alternative=proposal("return x == 5 or x < 5")
            ),
        ]
        self.calls, self.events, self.runs, self.checked = [], [], [], []
        self.trace, self.challenge, self.contract, self.budget = {}, {}, {}, []
        self.candidates = [
            sandbox.validate_edits({"quota.py": PRIMARY}, p["edits"])[1]
            for pair in self.answers[1:]
            for p in pair.values()
        ]
        self.outcomes = {diff: GREEN for diff in self.candidates}

    def respond(self, request):
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer offline-fixture"
        index = len(self.calls)
        self.calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": CFG.model,
                "usage": {"prompt_tokens": 123, "completion_tokens": [4000, 12000, 12000][index]},
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(self.answers[index])},
                    }
                ],
            },
        )

    def execute(self, files, diff, scripts):
        self.runs.append((len(self.calls), diff, scripts))
        return self.outcomes.get(diff, BASE), HASH

    def run(self, category=None):
        def emit(stage, *args, **kwargs):
            if stage == "model":
                self.events.append(kwargs["evidence"])

        def check(diff):
            self.checked.append(diff)
            return category if len(self.checked) == 1 else None

        task, repo, self.prepared = prepare()
        with (
            execution_trials.bind(
                self.execute, self.trace, challenge=self.challenge, contract=self.contract
            ),
            inference_budget.observe(self.budget),
        ):
            return flow.investigate(
                CFG, task, repo, emit, httpx.MockTransport(self.respond), candidate_check=check
            )

    def payload(self, index):
        return json.loads(self.calls[index]["messages"][1]["content"])


def test_transfer_distinguishes_pair_after_three_passes():
    trial = Trial()
    trial.outcomes[trial.candidates[0]] = (*GREEN[:3], "assertion", "pass")
    result = trial.run()
    assert execution_trials.current() is None
    assert [c["response_format"]["json_schema"]["name"] for c in trial.calls] == [
        "ContractSuite",
        "PairedCandidates",
    ]
    assert set(trial.calls[0]["response_format"]["json_schema"]["schema"]["properties"]) == set(
        SCRIPTS
    )
    assert all(c["store"] is False and c["model"] == CFG.model for c in trial.calls)
    assert trial.runs[0] == (1, None, tuple(SCRIPTS.values()))
    assert {d for n, d, _ in trial.runs if n == 2}.issuperset(trial.candidates[:2])
    assert all(tuple(SCRIPTS.values()) == scripts for _, _, scripts in trial.runs)
    assert trial.trace["baseline"] == list(BASE[:3]) and trial.contract["baseline"] == list(
        BASE[3:]
    )
    assert trial.trace["tests"] == list(SCRIPTS.values())[:3]
    assert [p["source"] for p in trial.contract["probes"]] == list(SCRIPTS.values())[3:]
    assert trial.trace["rounds"][0]["results"] == [["pass"] * 3] * 2
    assert trial.contract["rounds"] == [
        dict(prior=0, selected=1, results=[["assertion", "pass"], ["pass", "pass"]])
    ]
    assert trial.checked == [trial.candidates[1]] == [result["diff"]]
    assert trial.contract["strategy"] is None


def test_all_green_failure_changes_strategy_with_shared_budget_and_no_leak(monkeypatch):
    peers = []
    real = provider.Remote.ask

    def inspect(peer, *args, **kwargs):
        peers.append(peer)
        return real(peer, *args, **kwargs)

    monkeypatch.setattr(provider.Remote, "ask", inspect)
    trial = Trial()
    result = trial.run("independent")
    assert len(trial.checked) == 2 and trial.checked[-1] == result["diff"]
    assert trial.contract["strategy"] == "shared_assumption"
    assert len(trial.contract["rounds"]) == 2
    assert trial.payload(2)["diagnostic"].startswith(contract_trials.ADVICE["shared_assumption"])
    assert trial.payload(1)["sources"] == trial.payload(2)["sources"]
    assert "diagnostic" not in trial.payload(1)
    for token in [
        "sealed_link",
        "sealed_red",
        "hidden_marker",
        "hidden.py",
        HASH,
        *SCRIPTS.values(),
    ]:
        assert token not in repr((trial.calls, trial.events, result))
    tester, editor, repairer = peers
    assert tester is not editor and editor is repairer
    assert tester.allowance is editor.allowance and tester.usage is editor.usage
    assert editor.allowance.remaining == 0
    assert [r["stage"] for r in trial.budget] == ["plan", "edit", "repair"]
    assert [c["max_completion_tokens"] for c in trial.calls] == [4000, 12000, 12000]
    assert all(c["status"] == "complete" for c in trial.budget)


def test_bridge_is_pinned_to_original_slice_in_edit_and_repair_evidence():
    trial = Trial()
    trial.run("independent")
    assert trial.contract["bridges"] == ["client.py"]
    assert [r["stage"] for r in trial.events] == ["planning", "edit", "repair"]
    assert "client.py" in {r["path"] for r in trial.events[0]["retrieval"]}
    (window,) = trial.prepared.preview["bridge_windows"]
    for i, stage in enumerate(("edit", "repair"), 1):
        payload = trial.payload(i)
        piece = payload["sources"]["client.py"]
        assert "def accepts" in piece and len(piece) <= 4000
        assert piece == window["text"] and window["offset"] > 0
        assert CONSUMER.startswith(piece, window["offset"])
        receipt = evidence.capture(trial.prepared, payload, stage)
        assert receipt == trial.events[i]
        (span,) = [r for r in receipt["windows"] if r["path"] == "client.py"]
        assert span["pinned"] is False
        assert span["start"] == CONSUMER.count("\n", 0, window["offset"]) + 1
        assert span["sha256"] == sha256(piece.encode()).hexdigest()
        assert span["characters"] == len(piece)
        payload["sources"]["client.py"] = piece + "tamper"
        with pytest.raises(ValueError):
            evidence.capture(trial.prepared, payload, stage)


def test_long_pin_bridge_and_repair_bounds():
    task, repo, prepared = prepare(primary=PRIMARY + "# larger primary text\n" * 1600)
    preview = prepared.preview
    (bridge,) = preview["bridge_windows"]
    main = preview["pinned_windows"][0]
    assert "def under_limit" in main["text"] and "def accepts" in bridge["text"]
    assert len(main["text"]) + len(bridge["text"]) <= context_scope.MAX_CONTEXT_CHARACTERS
    assert len(wire.encode(context_scope.planning_payload(task.prompt, preview))) <= wire.LIMIT
    assert repo.files[bridge["path"]].startswith(bridge["text"], bridge["offset"])


@pytest.mark.parametrize(
    "flags",
    [
        {"sol_challenge": False},
        {"sol_execute": False},
        {"oss_benchmark": False},
        {"model": "other"},
        {"provider": "other"},
        {"base_url": "https://example.invalid/v1"},
    ],
)
def test_contract_requires_the_official_isolated_route(flags):
    with pytest.raises(ValueError):
        replace(CFG, **flags)


def test_contract_does_not_reuse_v8_receipts_or_accept_v8_runner():
    old = replace(CFG, sol_contract=False)
    assert CFG.route_id != old.route_id
    trial = Trial()
    with execution_trials.bind(trial.execute, {}, challenge={}):
        with pytest.raises(flow.FlowError):
            flow.investigate(
                CFG, *prepare()[:2], lambda *a, **k: None, httpx.MockTransport(trial.respond)
            )
    with execution_trials.bind(trial.execute, {}, challenge={}, contract={}):
        with pytest.raises(flow.FlowError):
            flow.investigate(
                old, *prepare(old)[:2], lambda *a, **k: None, httpx.MockTransport(trial.respond)
            )
    assert not trial.calls and not trial.runs


@pytest.mark.parametrize(
    "failure,category,expected",
    [
        (("assertion", "pass"), "independent", "consumer"),
        (("pass", "exception"), "independent", "preserve"),
        (("pass", "pass"), "upstream", "preserve"),
    ],
)
def test_repair_considers_transfer_and_calibrated_negative_control(failure, category, expected):
    trial = Trial()
    for diff in trial.candidates[:2]:
        trial.outcomes[diff] = (*GREEN[:3], *failure)
    trial.run(category)
    assert trial.contract["strategy"] == expected
    assert trial.payload(2)["diagnostic"].startswith(contract_trials.ADVICE[expected])
    assert "sealed_link" not in repr(trial.calls[2])


def test_duplicate_and_tautological_discovery_checks_do_not_dilute_original_trio():
    trial = Trial()
    trial.answers[0]["transfer"] = SCRIPTS["boundary"].replace("5.01", "3.01")
    trial.answers[0]["compatibility"] = "from client import accepts\nassert accepts(3)==accepts(3)"
    run = trial.execute

    def reject_empty(files, diff, programs):
        states, value = run(files, diff, programs)
        return tuple(s if p else "invalid" for p, s in zip(programs, states, strict=True)), value

    trial.execute = reject_empty
    trial.run()
    assert trial.trace["baseline"] == list(BASE[:3])
    assert all(scripts == (*list(SCRIPTS.values())[:3], "", "") for _, _, scripts in trial.runs)
    assert trial.contract["baseline"] == ["invalid", "invalid"]
    assert trial.contract["rounds"][0]["results"] == [["invalid", "invalid"]] * 2
    assert trial.contract["rounds"][0]["selected"] == trial.trace["rounds"][0]["static"]
