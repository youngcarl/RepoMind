"""Independent signal tests, no training fixtures, no upstream tests or API key."""

import pytest
from repomind import judged_trials as jt
from repomind import test_judge as judge

from scripts import oss100_judge_calibration as calibration

PASS = ["pass"] * 7
SOURCE = "from package import normalize\nvalue=normalize(4)\nassert value==1"
EVIDENCE = judge.receipts(
    [dict(path="api.py", start=1, end=1, snippet=">>> normalize(4)", kind="example")]
)


def score(src, base="pass", repeat=None, evidence=EVIDENCE):
    return judge.scores([src], [base], [repeat or base], evidence)[0]


@pytest.mark.parametrize(
    "source",
    [
        None,
        "",
        "pass",
        "assert True",
        "import p\nx=p.foo()\nassert x==x",
        "import p\np.foo()\nassert 1==1",
        "import p\nx=p.foo()\ny=0\nassert y==0",
        "import p\ntry:\n x=p.foo()\nexcept Exception: x=0\nassert x==1",
    ],
)
def test_abstain(source):
    assert score(source) == 0


def test_weights():
    assert 100 >= score(SOURCE) > score(SOURCE, evidence=[]) >= judge.TRUST
    assert judge.TRUST > score(SOURCE, "assertion") >= score(SOURCE, "exception")
    assert score(SOURCE, repeat="exception") == score(SOURCE, base="invalid") == 0
    assert judge.scores([SOURCE, SOURCE.replace("4", "2")], PASS[:2], PASS[:2], [])[1] == 0
    assert (
        judge.scores(
            [None, None, SOURCE], ["pass", "pass", "assertion"], ["pass", "pass", "assertion"], []
        )[2]
        == 0
    )


def test_selection():
    base = ["assertion"] + PASS[1:]
    regressed = PASS[:5] + ["exception", "pass"]
    assert judge.decide([base, regressed], [90] * 7, base, 1) == 0
    assert judge.decide([base, regressed], [90] * 5 + [55, 55], base, 0) == 1
    assert judge.decide([base, None], [90] * 7, base, 0) == 0
    assert judge.decide([base, PASS], [55] * 7, base, 0) == 0


def test_observation():
    assert judge.snapshot_assertion(PASS, None, "c")[-1] == "invalid"
    assert judge.snapshot_assertion(PASS, "b", "c")[-1] == "assertion"
    assert judge.snapshot_assertion(PASS, "b", None) == PASS
    assert judge.snapshot_assertion(PASS, "c", "c") == PASS


def test_never_accept_protocol_errors():
    for fake in [
        (tuple(PASS), None),
        (tuple(PASS[:3]), ("a" * 64, None)),
        (tuple(["pass"] * 6 + ["lost"]), (None, None)),
    ]:
        assert jt.run_checks(lambda *args: fake, {}, None, ()) == (["error"] * 7, None, None)


def test_calibration_only_counts_same_script_not_invalid_or_reverse():
    rows = [
        dict(reference=ref, baseline=PASS, scores=[w] * 7, old=dict(states=states))
        for ref, states, w in [
            (PASS, PASS[:6] + ["assertion"], 80),
            (PASS, ["exception"] + PASS[1:], 0),
            (PASS, ["invalid"] * 7, 90),
            (["assertion"] * 7, PASS, 80),
            (["assertion", "pass"] + PASS[2:], ["assertion", "error"] + PASS[2:], 90),
        ]
    ]
    r = calibration.summarize(rows)
    assert r["old_patches"] == 5 and r["detected"] == 2
    assert r["trusted_detected"] == r["assertion_detected"] == 1
    assert r["reverse_pairs"] == 7 and r["reverse_patches"] == 1
    assert r["first_five_detected"] == r["preferred_wrong"] == r["preferred_reference"] == 1
