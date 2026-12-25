"""Fail closed on invented differential or mutation evidence, also without API dependencies."""

from copy import deepcopy

import pytest
from repomind.probe_rank import challenge_rank, mutation_outcome, repair_strategy

from scripts.oss100_report import challenge_summary, verify_execution

GREEN = ["pass"] * 3
RED = ["assertion", "exception", "pass"]


@pytest.mark.parametrize(
    ("initial", "mutant", "expected"),
    [
        (GREEN, RED, "killed"),
        (RED, RED, "survived"),
        (GREEN, ["error", "invalid", "pass"], "unknown"),
        (["exception"] * 3, GREEN, "unknown"),
        (["assertion", "pass", "invalid"], ["assertion", "pass", "exception"], "survived"),
    ],
)
def test_mutation_requires_a_lost_pass(initial, mutant, expected):
    assert mutation_outcome(initial, mutant) == expected


def record():
    execution = dict(
        tests=["a", "b", "c"],
        baseline=RED,
        rounds=[dict(hashes=["0" * 64, "1" * 64], static=0, selected=1, results=[GREEN, GREEN])],
    )
    challenge = dict(
        control="a" * 64,
        category="independent",
        strategy="reinterpret",
        rounds=[
            dict(
                observed=["b" * 64, "a" * 64],
                differential=["drift", "equal"],
                mutant=dict(kind="condition", hash="2" * 64, results=RED, outcome="killed"),
            )
        ],
    )
    return deepcopy(dict(execution=execution, challenge=challenge))


def audit(data):
    screen = [dict(candidates=[dict(state="viable")] * 2, selected=0)]
    return verify_execution(data["execution"], screen, dict(ok=False), challenge=data["challenge"])


def test_report_recomputes_ranking_and_measurements():
    data = record()
    assert audit(data)["rounds"][0]["selected"] == 1
    assert challenge_summary([data]) == dict(
        mutants=1, killed=1, comparisons=2, drift=1, branch_swaps=1, repairs=1
    )
    assert challenge_rank(RED, [GREEN, GREEN], 0, ["drift", "unknown"]) == 0


@pytest.mark.parametrize(
    "field",
    [
        "observed",
        "mutant",
        "strategy",
        "delta",
        "winner",
        "identity",
        "output",
        "control",
        "invalid",
    ],
)
def test_reject_altered_execution(field):
    data = record()
    c = data["challenge"]
    event = c["rounds"][0]
    r = data["execution"]["rounds"][0]
    if field == "observed":
        event["observed"][0] = "bogus"
    elif field == "mutant":
        event["mutant"]["results"] = GREEN
    elif field == "strategy":
        c["strategy"] = "trace"
    elif field == "delta":
        event["differential"][0] = "equal"
    elif field == "winner":
        r["selected"] = 0
    elif field == "identity":
        event["mutant"]["hash"] = r["hashes"][0]
    elif field == "output":
        event["stdout"] = "untrusted"
    elif field == "control":
        data["execution"]["baseline"][2] = "error"
    else:
        r["results"][0][2] = "invalid"
    with pytest.raises(ValueError):
        audit(data)


@pytest.mark.parametrize(
    ("status", "delta", "outcome", "strategy"),
    [
        (GREEN, "equal", "survived", "blind_spot"),
        (GREEN, "drift", "killed", "narrow"),
        (RED, "equal", "killed", "trace"),
        (["pass", "exception", "pass"], "equal", "unknown", "boundary"),
        (["invalid"] * 3, "unknown", "unknown", "contract"),
    ],
)
def test_feedback_depends_on_failure_trajectory(status, delta, outcome, strategy):
    data = record()
    data["execution"]["rounds"][0]["results"][1] = status
    data["challenge"]["rounds"][0]["differential"][1] = delta
    data["challenge"]["rounds"][0]["mutant"]["outcome"] = outcome
    assert repair_strategy("independent", data["execution"], data["challenge"]) == strategy
