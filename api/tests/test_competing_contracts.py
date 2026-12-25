"""Policy votes do not depend on candidate presentation order or oracle artifacts."""

import itertools
import random

import pytest
from repomind import policy_rank as rank
from repomind import policy_trials

from scripts import oss100_judge_calibration as cal

P = ["pass"] * 10
W = [90] * 10
U = ["unknown"] * 2


def lose(*indices):
    values = P.copy()
    for i in indices:
        values[i] = "assertion"
    return values


def test_roles():
    programs = [f"from kit import call{i}\nassert call{i}(4)==2" for i in range(10)]
    red = lose(0, 1, 2, 3, 4, 5, 7, 8, 9)
    weights = rank.weights(programs, red, red, [])
    assert all(weights[i] >= 60 for i in (0, 3, 6, 9))
    assert all(weights[i] < 60 for i in (1, 2, 4, 5, 7, 8))
    assert weights[2] == weights[4] == 0
    assert rank.weights(programs, red, P, [])[:6] == [0] * 6


@pytest.mark.parametrize(
    "bad", ["assert v==v", "assert v or True", "v=0\nassert v==1", "assert False"]
)
def test_vacuous(bad):
    src = "import kit\nv=kit.state()\n" + bad
    assert rank.weights([src], ["pass"], ["pass"], []) == [0]


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (lose(0), P, (0, "abstain")),
        (lose(5, 8), P, (0, "abstain")),
        (lose(0, 3), P, (1, "corroborated")),
        (lose(0, 7), P, (1, "corroborated")),
        (lose(0, 7), lose(5), (0, "rival")),
        (lose(2), P, (0, "abstain")),
        (lose(2, 4), P, (1, "protection")),
        (lose(2), lose(6), (0, "conflict")),
        (lose(1), lose(2), (0, "conflict")),
        (P, None, (0, "unpaired")),
    ],
)
def test_precedence(a, b, expected):
    assert rank.decide([a, b], W, P, 0, 0, U) == expected


def test_order_equivariance():
    rng = random.Random(5)
    for bits in itertools.product(range(2), repeat=10):
        a, b = [
            [rng.choice(("pass", "exception", "error", "assertion")) for _ in bits]
            for j in range(2)
        ]
        weights = [90 * i for i in bits]
        delta = rng.sample(("equal", "unknown", "drift"), 2)
        left, why = rank.decide([a, b], weights, P, 0, 1, delta)
        right, reason = rank.decide([b, a], weights, P, 1, 0, delta[::-1])
        assert left == 1 - right and reason == why


def test_missing_results_never_rewarded():
    weak = P.copy()
    weak[2] = "error"
    assert rank.decide([weak, lose(2)], W, P, 1, 0, U) == (1, "abstain")
    assert policy_trials.run_checks(lambda *args: (tuple(P), ["a", "b"]), {}, None, ()) == (
        ["error"] * 10,
        None,
        None,
    )


def test_replay_distinguishes_clean_and_ambiguous():
    rows = [
        dict(reference=ref, baseline=P, scores=W, old=dict(states=wrong))
        for ref, wrong in (
            (P, lose(5)),
            (P, lose(9, 3)),
            (lose(2, 4), P),
            (lose(4), lose(2)),
            (P, ["invalid"] * 10),
        )
    ]
    s = cal.summarize(rows, policy=True)
    assert s["detected"] == 3 and s["net_clean"] == 2
    assert s["preferred_reference"] == s["preferred_wrong"] == 1
    assert s["abstained"] == 3
