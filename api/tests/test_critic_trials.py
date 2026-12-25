"""Guard selection and repair from single-assertion or faulty-reviewer bias."""

import itertools

import pytest
from repomind import critic_rank, critic_trials, patch_critic, policy_trials

from api.tests import test_policy_flow as v11

GREEN = ["pass"] * 4
DANGER = ["assertion", "pass", "pass", "exception"]
DIFF = "--- a/pkg.py\n+++ b/pkg.py\n@@ -1 +1 @@\n-x=1\n+x=2\n"


def test_every_combination_is_order_invariant_and_requires_specific_positive_proof():
    for roles in itertools.product((False, True), repeat=4):
        states = ["assertion" if bit else "pass" for bit in roles]
        for prior in (0, 1):
            pair = [states, GREEN][:: 1 - 2 * prior]
            expected = sum(roles) >= 2 and (roles[1] or roles[3])
            winner, reason = critic_rank.decide(prior, GREEN, GREEN, pair)
            assert (winner != prior) == expected == (reason == "corroborated")


@pytest.mark.parametrize("state", ["invalid", "error", "assertion", "exception"])
def test_clean_challenger_cannot_use_missing_or_contradictory_evidence(state):
    alternative = ["pass", state, "pass", "pass"]
    assert critic_rank.decide(0, GREEN, GREEN, [DANGER, alternative]) == (0, "conflict")
    base = [state, "pass", "pass", "pass"]
    assert critic_rank.decide(1, base, GREEN, [GREEN, DANGER]) == (1, "advisory")
    assert critic_rank.decide(1, GREEN, base, [GREEN, DANGER]) == (1, "advisory")
    assert critic_rank.decide(0, GREEN, GREEN, [DANGER, None]) == (0, "unpaired")


def test_do_not_trade_a_trusted_check_for_a_critic_win():
    assert critic_rank.loses(1, [["error"], ["pass"]], [60])
    assert not critic_rank.loses(1, [["error"], ["pass"]], [59])
    assert not critic_rank.loses(1, [None, ["pass"]], [95])
    assert critic_rank.decide(0, GREEN, GREEN, [DANGER, GREEN], protected=True) == (0, "protected")


@pytest.mark.parametrize("alternative,expected", [(GREEN, 1), (DANGER, 0)])
def test_actual_session_swaps_or_passes_only_fixed_feedback(alternative, expected):
    calls = []
    probes = patch_critic.Critique(
        **{
            key: f"from pkg import run\nvalue = run({i})\nassert value == {i}"
            for i, key in enumerate(patch_critic.Critique.model_fields)
        }
    )

    def runner(files, diff, tests):
        if len(tests) == 4:
            return tuple(GREEN if not diff else DANGER if diff == DIFF else alternative)
        return ("pass",) * 10, (None, None)

    session = critic_trials.Session(runner, {}, {}, {}, {}, {}, {}, [])
    session.attach(lambda data: calls.append(data) or probes)
    session.calibrate(policy_trials.PolicySuite(**v11.SUITE), "Preserve the public value")
    session._pair = {"pkg.py": "x=1\n"}, [DIFF, DIFF.replace("+x=2", "+x=3")]
    for _ in range(2):
        results = [["pass"] * 10, ["pass"] * 10]
        winner = session.rank(results, [None, None], 0, 0)
        assert winner == expected
        session.trace["rounds"].append(dict(selected=winner, results=results, static=0))
        session.challenge["rounds"].append(dict(differential=[None, None], mutant=None))
        for part in (session.critic, session.policy, session.judge, session.contract):
            assert part["rounds"][-1]["selected"] == expected
        if len(calls) == 1 and len(session.trace["rounds"]) == 1:
            feedback = session.repair("independent")
            assert ("Corroborated review" in feedback) == (expected == 0)
            assert "from pkg" not in feedback and "value ==" not in feedback
    assert len(calls) == 1 and calls[0]["proposal"] == DIFF
    assert session.critic["status"] == "sealed"


def test_malformed_runner_outputs_never_create_a_vote():
    for value in (["pass"] * 4, ("pass",), ("forged",) * 4, None):
        trial = critic_trials.Session(lambda *a: value, {}, {}, {}, {}, {}, {}, [])
        assert trial._check({}, None, ()) == ["error"] * 4
