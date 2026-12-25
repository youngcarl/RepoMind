"""Per-file gates must reject cherry-picked improvements and fail closed on drift."""

import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import check_ranking as gate
from scripts import eval_ranking, ranking_cases


@pytest.fixture(scope="module")
def run():
    return eval_ranking.evaluate()


@pytest.fixture()
def pair(run):
    return deepcopy(run), gate.load_baseline()


def test_gate_loads_baseline_relative_to_script_without_writing(tmp_path):
    baseline = gate.BASELINE.read_bytes()
    result = subprocess.run(
        [sys.executable, str(Path(gate.__file__).resolve())],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert b"36 queries, 50 targets" in result.stdout
    assert not list(tmp_path.iterdir())
    assert gate.BASELINE.read_bytes() == baseline


def test_swapping_two_correct_targets_leaves_all_metrics_unchanged_but_fails(
    pair, monkeypatch, capsys
):
    report, baseline = pair
    row = report["suites"][0]["cases"][1]
    ranks = row["runs"]["full"]
    assert set(row["targets"]) == {"desk/holds.py", "desk/fines.py"}
    assert ranks["hit@1"] == ranks["recall@3"] == ranks["rr@8"] == 1
    # Both top files are correct in both orders: one improves, one regresses.
    ranks["retrieved"] = ["desk/fines.py", "desk/holds.py"]
    assert gate.regressions(report, baseline) == ["v1#02 (library-py) desk/holds.py: 1 -> 2"]
    monkeypatch.setattr(eval_ranking, "evaluate", lambda: report)
    assert gate.main([]) == 1
    message = capsys.readouterr().err
    assert "v1#02" in message and "desk/holds.py: 1 -> 2" in message


def test_misses_are_explicit_and_failures_accumulate(pair):
    report, baseline = pair
    for suite in report["suites"]:
        suite["cases"][0]["runs"]["full"]["retrieved"] = []
    failures = gate.regressions(report, baseline)
    assert len(failures) == 3
    assert all("-> 9 (miss)" in line for line in failures)
    assert "challenge#01 (orchard-py) garden/limits.py: 2 -> 9 (miss)" in failures


def test_improvements_without_losses_pass_and_do_not_rewrite_baseline(pair):
    report, baseline = pair
    original = deepcopy(baseline)
    report["suites"][0]["cases"][3]["runs"]["full"]["retrieved"] = ["desk/shelf.py"]
    report["suites"][0]["cases"][0]["runs"]["body"]["retrieved"] = []
    assert gate.regressions(report, baseline) == []
    assert baseline == original


@pytest.mark.parametrize("bad", [True, False, None, "1", 1.0, -1, 0, 10, [], {}])
def test_invalid_ranks_rejected_not_coerced(pair, bad):
    report, baseline = pair
    baseline["suites"]["v1"]["cases"][0]["ranks"]["desk/loans.py"] = bad
    with pytest.raises(ValueError, match="desk/loans.py: invalid baseline rank"):
        gate.regressions(report, baseline)


@pytest.mark.parametrize("source", ["baseline", "report"])
@pytest.mark.parametrize(
    "fault", ["omitted", "duplicate", "reordered", "changed", "wrong-project", "extra"]
)
def test_question_identity_is_checked_even_at_constant_count(pair, source, fault):
    report, baseline = pair
    rows = (baseline["suites"]["challenge"] if source == "baseline" else report["suites"][1])[
        "cases"
    ]
    if fault == "omitted":
        rows.pop()
    elif fault == "duplicate":
        rows[1] = deepcopy(rows[0])
    elif fault == "reordered":
        rows.reverse()
    elif fault == "changed":
        rows[0]["query"] += "。"
    elif fault == "wrong-project":
        rows[0]["project"] = "wrong"
    else:
        rows.append(rows[-1])
    with pytest.raises(ValueError, match="challenge"):
        gate.regressions(report, baseline)


def test_source_content_only_drift_requires_review(pair, monkeypatch):
    report, baseline = pair
    projects = deepcopy(ranking_cases.PROJECTS)
    projects["orchard-py"][0]["garden/limits.py"] += "# comment only\n"
    monkeypatch.setattr(ranking_cases, "PROJECTS", projects)
    with pytest.raises(ValueError, match="challenge: corpus changed"):
        gate.regressions(report, baseline)


@pytest.mark.parametrize(
    "fault",
    [
        "target",
        "same-rank",
        "hash",
        "version",
        "missing-suite",
        "report-suite",
        "report-target",
        "count",
    ],
)
def test_invalid_suite_schema_and_target_integrity(pair, fault):
    report, baseline = pair
    suite = baseline["suites"]["v1"]
    if fault == "target":
        suite["cases"][1]["ranks"].pop("desk/holds.py")
    elif fault == "same-rank":
        suite["cases"][1]["ranks"]["desk/fines.py"] = 1
    elif fault == "hash":
        suite["corpus_sha256"] = "0" * 64
    elif fault == "version":
        baseline["schema"] = True
    elif fault == "missing-suite":
        del baseline["suites"]["challenge"]
    elif fault == "report-suite":
        report["suites"][1] = report["suites"][0]
    elif fault == "report-target":
        report["suites"][0]["cases"][1]["targets"] = ["desk/holds.py"] * 2
    else:
        report["suites"][0]["queries"] = 15
    with pytest.raises(ValueError):
        gate.regressions(report, baseline)


@pytest.mark.parametrize(
    "bad", [None, ["desk/loans.py"] * 2, ["not-in-snapshot.py"], [[]], "desk/loans.py"]
)
def test_retrieved_paths_must_be_real_and_unique(pair, bad):
    report, baseline = pair
    report["suites"][0]["cases"][0]["runs"]["full"]["retrieved"] = bad
    with pytest.raises(ValueError, match="full-mode"):
        gate.regressions(report, baseline)


@pytest.mark.parametrize("text", ['{"a":{"x":2,"x":1}}', '{"schema":', "[]", "null"])
def test_malformed_or_duplicate_json_is_not_repaired(run, tmp_path, monkeypatch, text, capsys):
    path = tmp_path / "baseline.json"
    path.write_text(text, encoding="utf8")
    monkeypatch.setattr(gate, "BASELINE", path)
    monkeypatch.setattr(eval_ranking, "evaluate", lambda: run)
    assert gate.main([]) == 2
    err = capsys.readouterr().err
    assert "manual review required" in err
    if '"x":2' in text:
        assert "duplicate JSON key" in err
    assert path.read_text(encoding="utf8") == text


def test_no_automatic_update_or_alternate_baseline_flags():
    for flag in ("--update", "--baseline"):
        with pytest.raises(SystemExit) as error:
            gate.main([flag])
        assert error.value.code == 2
