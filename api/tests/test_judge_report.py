"""Replay v10 receipts offline; never execute probe source or contact a provider."""

import json
import subprocess
import sys
import zipfile
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import pytest
from repomind import judged_trials

from scripts import oss100_report as report


def fixture(*, masked=False, unstable=False):
    """Five checks prefer B; its changed baseline snapshot makes the judge choose A."""
    base = ("assertion", "assertion", "pass", "assertion", "pass", "assertion", "pass")

    def observe(files, diff, tests):
        assert not files and diff is None and len(tests) == 7
        return base, ("a" * 64, None if unstable else "b" * 64)

    trace, challenge, contract, judge = {}, {}, {}, {}
    runtime = judged_trials.Session(observe, trace, challenge, contract, judge)
    checks = {
        key: f"from demo import {key}\nassert {key}(1) == 2"
        for key in judged_trials.JudgeSuite.model_fields
    }
    if masked:
        checks["boundary"] += "\npassword='synthetic'"
        checks["compatibility"] += "\npassword='synthetic'"
        checks["rival"] += "\npassword='synthetic'"
    evidence = [
        dict(path="src/demo.py", start=2, end=3, kind="example", snippet=">>> legacy(1)\n2")
    ]
    runtime.calibrate(judged_trials.JudgeSuite(**checks), "Change parsing", evidence=evidence)
    results = [
        ["pass", "pass", "pass", "assertion", "pass", "pass", "pass"],
        ["pass"] * 6 + ["assertion"],
    ]
    delta = ["equal", "equal"]
    winner = runtime.rank(results, delta, 0, 0)
    trace["rounds"].append(
        dict(hashes=["c" * 64, "d" * 64], static=0, selected=winner, results=results)
    )
    challenge["rounds"].append(dict(observed=["a" * 64] * 2, differential=delta, mutant=None))
    return dict(
        trace=trace,
        challenge=challenge,
        contract=contract,
        judge=judge,
        screening=[
            dict(
                candidates=[dict(state="viable", risk=0, signals=[]) for _ in range(2)],
                selected=0,
                reason="primary",
            )
        ],
        row=dict(ok=True, patch=trace["rounds"][0]["hashes"][winner]),
    )


def test_verifies_prior_and_final_choice_separately():
    args = fixture()
    result = report.verify_execution(**args)
    judge = args["judge"]
    assert len(result["probes"]) == 3
    assert args["contract"]["rounds"][0]["prior"] == 0
    assert judge["rounds"][0]["prior"] == 1
    assert (
        result["rounds"][0]["selected"]
        == args["contract"]["rounds"][0]["selected"]
        == judge["rounds"][0]["selected"]
        == 0
    )
    assert (
        judge["scores"][1] == judge["scores"][5] == 55
    )  # competing hypotheses alone cannot decide
    assert report.judge_summary([dict(judge={}), dict(judge=judge)]) == dict(
        tasks=1, evidence=1, grounded=1, tests=7, trusted=3, swaps=1
    )


def test_no_snapshot_abstains():
    args = fixture(unstable=True)
    result = report.verify_execution(**args)
    judge = args["judge"]
    assert judge["snapshot"] is None and judge["repeat"][6] == "invalid" and judge["scores"][6] == 0
    assert result["rounds"][0]["selected"] == 1


def test_sensitive_probes_are_masked_before_replay():
    args = fixture(masked=True)
    result = report.verify_execution(**args)
    assert result["probes"][1]["source"] is None
    assert args["contract"]["probes"][1]["source"] is None
    assert args["judge"]["probes"][0]["source"] is None
    assert all(args["judge"]["scores"][i] == 0 for i in (1, 4, 5))
    assert "synthetic" not in json.dumps([result, args["contract"], args["judge"]])


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("scores", 0), True),
        (("scores", 1), 100),
        (("scores",), []),
        (("baseline", 1), "invalid"),
        (("repeat",), ["pass"] * 6),
        (("repeat", 2), "invalid"),
        (("repeat", 5), "pass"),
        (("repeat", 6), "invalid"),
        (("snapshot",), "a" * 63),
        (("snapshot",), None),
        (("probes", 0, "source"), "import fake"),
        (("probes", 1, "sha256"), "x" * 64),
        (("probes", 0, "extra"), "unexpected"),
        (("probes",), []),
        (("rounds",), []),
        (("rounds", 0, "prior"), 0),
        (("rounds", 0, "selected"), False),
        (("rounds", 0, "results", 0), None),
        (("rounds", 0, "results", 1), ["pass", "pass"]),
        (("rounds", 0, "results", 0, 0), "missing"),
        (("evidence", 0, "path"), "../other.py"),
        (("evidence", 0, "path"), "src/tests/check.py"),
        (("evidence", 0, "kind"), "grading"),
        (("evidence", 0, "end"), 18),
        (("evidence", 0, "start"), True),
        (("evidence", 0, "start"), 4),
        (("evidence", 0, "snippet"), "raw"),
        (("evidence", 0, "symbols"), ["a" * 64] * 2),
        (("evidence", 0, "symbols"), []),
        (("evidence", 0, "sha256"), "Z" * 64),
        (("unexpected",), True),
    ],
)
def test_malformed_or_inconsistent_judge_rejected(path, value):
    args = fixture()
    current = args["judge"]
    for key in path[:-1]:
        current = current[key]
    current[path[-1]] = value
    with pytest.raises(ValueError):
        report.verify_execution(**args)


def test_rejects_overlapping_receipts_and_incorrect_contract_selection():
    args = fixture()
    evidence = args["judge"]["evidence"]
    evidence.append(dict(evidence[0], sha256="0" * 64, start=3, end=4))
    with pytest.raises(ValueError, match="evidence span"):
        report.verify_execution(**args)
    evidence.pop()
    args["contract"]["rounds"][0]["selected"] = 1
    with pytest.raises(ValueError, match="contract ranking"):
        report.verify_execution(**args)


def test_skipped_probe_session_requires_all_records_empty():
    assert (
        report.verify_execution({}, [], dict(ok=False), challenge={}, contract={}, judge={}) == {}
    )
    with pytest.raises(ValueError, match="unbound judge"):
        report.verify_execution(
            {}, [], dict(ok=False), challenge={}, contract={}, judge=fixture()["judge"]
        )


def test_isolated_replay_needs_no_installed_packages():
    src = """
import sys, json
sys.path.insert(0,sys.argv[1])
import oss100_report
oss100_report.verify_execution(**json.loads(sys.stdin.read()))
assert "repomind.judged_trials" not in sys.modules
assert "pydantic" not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", src, str(Path(report.__file__).parent)],
        input=json.dumps(fixture()),
        text=True,
        check=True,
        timeout=20,
    )


def test_v10_batch_emits_individual_judge_and_summary(monkeypatch, tmp_path):
    data = fixture()
    row = data.pop("row")

    def usage(n):
        return dict(calls=n, reported_calls=n, input_tokens=n, output_tokens=n)

    row.update(
        id="repo-1",
        profile="judge-v10",
        outcome="delivered",
        status="delivered",
        repaired=False,
        usage=usage(2),
        locator_usage=usage(1),
    )
    raw = dict(row, **data, stage="delivered")
    raw["execution"] = raw.pop("trace")
    raw["budget"] = [
        dict(stage=stage, limit=limit, input=1, output=1, effort="medium", status="complete")
        for stage, limit in (("locate", 4000), ("plan", 4000), ("edit", 12000))
    ]
    summary = dict(
        profile="judge-v10",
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
        return dict(planned=1, delivered=1, results=[deepcopy(row)], manifest_sha256=report.PIN)

    monkeypatch.setattr(report.base, "audit", audited)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        result = report.audit_batch(z, tmp_path, set())
    with zipfile.ZipFile(buf) as z:
        assert json.loads(z.read("first/repo-1/judge.json")) == raw["judge"]
    assert result["judge"] == report.judge_summary(result["results"])
    assert "v1.1.64" in report.notes([result])
