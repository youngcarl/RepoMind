"""Policy receipts are replayed without the online runtime, network, or repository code."""

import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from repomind import policy_trials

from scripts import oss100_report as report


def example(*, missing=False, masked=False, conflict=False):
    def observe(files, diff, tests):
        assert not files and diff is None and len(tests) == 10
        states = ["pass"] * 10
        for i in (0, 3, 5, 8, 9):
            states[i] = "assertion"
        return tuple(states), ("a" * 64, "b" * 64)

    trace, challenge, contract, judge, policy = {}, {}, {}, {}, {}
    session = policy_trials.Session(observe, trace, challenge, contract, judge, policy)
    sources = {
        field: f"from demo import {field}\nassert {field}(1) == 2"
        for field in policy_trials.PolicySuite.model_fields
    }
    if masked:
        for field in ("boundary", "transfer", "rival", "alternate"):
            sources[field] += "\npassword='synthetic'"
    evidence = [
        dict(path="lib/demo.py", start=3, end=4, kind="example", snippet=">>> roundtrip(1)\n2")
    ]
    session.calibrate(policy_trials.PolicySuite(**sources), "Parsing", evidence=evidence)
    left, right = ["pass"] * 10, ["pass"] * 10
    left[7] = left[9] = "assertion"
    if conflict:
        left[3] = right[6] = "assertion"
    results = [left, None if missing else right]
    delta = ["equal", "unknown" if missing else "equal"]
    winner = session.rank(results, delta, 0, 0)
    hashes = ["c" * 64, None if missing else "d" * 64]
    trace["rounds"].append(dict(hashes=hashes, results=results, static=0, selected=winner))
    challenge["rounds"].append(
        dict(differential=delta, observed=["a" * 64, None if missing else "a" * 64], mutant=None)
    )
    viable = dict(state="viable", risk=0, signals=[])
    screen = dict(
        candidates=[viable, dict(state="invalid") if missing else viable],
        selected=0,
        reason="primary",
    )
    return dict(
        trace=trace,
        screening=[screen],
        row=dict(ok=True, patch=hashes[winner]),
        challenge=challenge,
        contract=contract,
        judge=judge,
        policy=policy,
    )


def test_ten_checks_change_selection_without_rewriting_prior():
    f = example()
    report.verify_execution(**f)
    assert f["judge"]["scores"][0] < 60 <= f["policy"]["weights"][0]
    for key in ("trace", "contract", "judge", "policy"):
        assert f[key]["rounds"][0]["selected"] == 1
    assert f["policy"]["rounds"][0]["prior"] == 0
    assert report.policy_summary([f, dict(policy={})]) == dict(
        tasks=1, tests=10, trusted=8, swaps=1, reasons={"corroborated": 1}
    )


def test_intermediate_winners_need_not_match_the_final_winner():
    f = example(conflict=True)
    report.verify_execution(**f)
    assert f["contract"]["rounds"][0]["prior"] == 0
    assert f["judge"]["rounds"][0]["prior"] == 1
    assert f["policy"]["rounds"][0]["prior"] == 0
    assert f["policy"]["rounds"][0]["reason"] == "conflict"
    f["judge"]["rounds"][0]["prior"] = 0
    with pytest.raises(ValueError, match="judge ranking"):
        report.verify_execution(**f)


def test_missing_second_candidate_has_no_votes():
    f = example(missing=True)
    report.verify_execution(**f)
    turn = f["policy"]["rounds"][0]
    assert turn["results"][1] is None and turn["reason"] == "unpaired"
    turn["results"][1] = ["pass"] * 3
    with pytest.raises(ValueError, match="candidate mismatch"):
        report.verify_execution(**f)


def test_masked_sources_zeroed_before_calculating_policy_weights():
    f = example(masked=True)
    result = report.verify_execution(**f)
    assert all(f["policy"]["weights"][i] == 0 for i in (1, 3, 5, 8))
    assert "synthetic" not in json.dumps([result, f["contract"], f["judge"], f["policy"]])


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("weights", 0), True),
        (("weights", 9), 0),
        (("weights",), [0] * 9),
        (("probes",), []),
        (("probes", 2, "sha256"), "z" * 64),
        (("probes", 0, "source"), "assert True"),
        (("baseline",), ["pass"] * 4),
        (("repeat", 2), "pass"),
        (("repeat",), ["wrong"] * 3),
        (("rounds",), []),
        (("rounds", 0, "prior"), 1),
        (("rounds", 0, "selected"), True),
        (("rounds", 0, "reason"), "protection"),
        (("rounds", 0, "results", 0), None),
        (("rounds", 0, "results", 1), ["invalid"] * 2),
        (("rounds", 0, "results", 0, 2), "pass"),
        (("extra",), 1),
    ],
)
def test_tampered_policy_is_rejected(path, value):
    f = example()
    part = f["policy"]
    for key in path[:-1]:
        part = part[key]
    part[path[-1]] = value
    with pytest.raises(ValueError):
        report.verify_execution(**f)


def test_policy_has_to_be_bound_to_an_identical_judge_session():
    f = example()
    f.pop("judge")
    with pytest.raises(ValueError, match="missing judge"):
        report.verify_execution(**f)
    empty = dict(trace={}, screening=[], row=dict(ok=False), challenge={}, contract={}, judge={})
    assert report.verify_execution(**empty, policy={}) == {}
    with pytest.raises(ValueError, match="unbound policy"):
        report.verify_execution(**empty, policy=f["policy"])


def test_isolated_policy_replay_stdlib_only():
    script = """
import sys,json
sys.path.insert(0,sys.argv[1])
import oss100_report
oss100_report.verify_execution(**json.loads(sys.stdin.read()))
assert not {'pydantic','repomind.policy_trials','repomind.judged_trials'}.intersection(sys.modules)
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", script, str(Path(report.__file__).parent)],
        input=json.dumps(example()),
        text=True,
        check=True,
        timeout=20,
    )


def test_policy_batch_archive_and_plan_allowance(monkeypatch, tmp_path):
    data = example()
    row = data.pop("row")

    def usage(n):
        return dict(calls=n, reported_calls=n, input_tokens=n, output_tokens=n)

    row.update(
        id="repo-1",
        profile="policy-v11",
        outcome="delivered",
        status="delivered",
        repaired=False,
        usage=usage(2),
        locator_usage=usage(1),
    )
    raw = dict(row, **data, stage="delivered")
    raw["execution"] = raw.pop("trace")
    raw["policy_trial"] = raw.pop("policy")
    raw["policy"] = "pass"  # independent release gate verdict
    raw["budget"] = [
        dict(stage=stage, limit=limit, input=1, output=1, effort="medium", status="complete")
        for stage, limit in (("locate", 4000), ("plan", 6000), ("edit", 12000))
    ]
    with pytest.raises(ValueError, match="different budget"):
        report.verify_trace(raw["budget"], dict(row, profile="judge-v10"))
    summary = dict(
        profile="policy-v11",
        index_policy="bounded_tables_v2",
        planned=1,
        attempted=1,
        delivered=1,
        results=[raw],
    )
    (tmp_path / "repo-1").mkdir()
    (tmp_path / "repo-1" / "report.json").write_bytes(report.encode(raw))
    (tmp_path / "report.json").write_bytes(report.encode(summary))

    def audited(*args, **kwargs):
        return dict(
            label="first",
            planned=1,
            delivered=1,
            results=[row.copy()],
            manifest_sha256=report.PIN,
            total_usage=usage(3),
        )

    monkeypatch.setattr(report.base, "audit", audited)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        result = report.audit_batch(z, tmp_path, set())
    with zipfile.ZipFile(buf) as z:
        for key in ("contract", "judge", "policy"):
            assert (
                json.loads(z.read(f"first/repo-1/{key}.json"))
                == raw["policy_trial" if key == "policy" else key]
            )
    assert result["policy"] == report.policy_summary(result["results"])
    monkeypatch.setattr(report.base, "section", lambda *a, **kw: "")
    html = report.render([result])
    assert "v1.1.65" in html and "规划至多 6,000" in html
