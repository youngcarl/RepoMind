"""Reproduce the frozen report without timing assertions or network access."""

import json
from pathlib import Path

import pytest

from scripts import eval_identifier as bench

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def report():
    return bench.evaluate()


def test_authored_splits_independent_and_complete(report):
    assert not (bench.identifier_cases.DEV.keys() & bench.identifier_cases.HOLDOUT.keys())
    for name in ("dev", "holdout"):
        row = report[name]
        assert (row["projects"], row["positive"], row["negative"]) == (2, 20, 4)
        assert not any("hit@1" in c["runs"]["full"] for c in row["cases"] if not c["targets"])
        assert (
            row["gains"] - row["losses"]
            == row["metrics"]["identifier"]["hits"] - row["metrics"]["full"]["hits"]
        )
    assert report["legacy"]["positive"] == 36


def test_frozen_per_query_and_controls(report):
    for name, suite in report.items():
        assert set(suite["metrics"]) == set(bench.MODES)
        assert len(suite["cases"]) == suite["positive"] + suite["negative"] > 0
        if name not in bench.SETS:
            assert all(len(c["targets"]) == 1 for c in suite["cases"])
        for case in suite["cases"]:
            for mode, pred in case["runs"].items():
                if mode.startswith("no_") and pred["alignment"]:
                    assert pred["alignment"]["rule"] != mode[3:]
                got = pred["retrieved"]
                assert len(set(got)) == len(got) <= 8
                gold = set(case["targets"])
                if not gold:
                    assert pred["false_hit"] == bool(got)
                    continue
                assert pred["hit@1"] == bool(gold.intersection(got[:1]))
                assert pred["recall@3"] == len(gold.intersection(got[:3])) / len(gold)
    assert report["dev"]["metrics"]["identifier"]["hits"] == 18
    assert report["holdout"]["metrics"]["identifier"]["hits"] == 20
    assert report["holdout"]["metrics"]["identifier"]["false_hits"] == 1
    assert report["legacy"]["losses"] == 0


def test_report_is_deterministic_and_offline(report):
    content = bench.render(report)
    assert content.encode() == (ROOT / "web/public/identifier-lab.html").read_bytes()
    assert "default-src 'none'" in content and "<script" not in content
    assert content.count("<details>") == sum(len(s["cases"]) for s in report.values())
    assert "p95" not in json.dumps(report)
    assert "机械变体" in content and "保留集" in content


def test_diagnostic_markup_escaped(report):
    case = dict(report["dev"]["cases"][0])
    case["query"] = "<script>bad()</script>"
    case["targets"] = ["p/<embed>.py"]
    html = bench._detail(case)
    assert "<script>" not in html and "&lt;script&gt;" in html and "<embed>" not in html


def test_negative_controls_validate_evidence():
    with pytest.raises(ValueError, match="citation"):
        bench._predict({"a.py": "ok"}, [], [{"path": "outside.py"}])
