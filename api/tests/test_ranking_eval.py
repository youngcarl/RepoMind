"""Regression tests for the fixed corpora, citation gate and retrieval ablations."""

import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from repomind import indexer

from scripts import eval_ranking, eval_retrieval, ranking_cases

MODES = {"body", "lexical", "full"}


@pytest.fixture(scope="module")
def report():
    return eval_ranking.evaluate()


@pytest.mark.parametrize(
    ("projects", "expected"),
    [
        (
            eval_retrieval.PROJECTS,
            "0c1ae5c309ea4e833620802def301f708418d4445d4fe9c863d8729d4dda8aa6",
        ),
        (
            ranking_cases.PROJECTS,
            "2458799f27ae8e8254445b59f7b3b32f2ad5077f6e98a69ad735f22379e82deb",
        ),
    ],
    ids=["v1", "challenge"],
)
def test_frozen_queries_labels_and_source_text(projects, expected):
    encoded = json.dumps(projects, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode()).hexdigest() == expected


def test_challenge_covers_both_languages_real_one_hop_pairs_and_distractors():
    seen = set()
    pairs = 0
    languages = set()
    for name, (files, questions) in ranking_cases.PROJECTS.items():
        assert name not in eval_retrieval.PROJECTS
        assert eval_retrieval.snapshot(files) == files
        assert len(files) == 10 and len(questions) == 5
        graph = indexer.build_index(files)
        languages.update(row["language"] for row in graph["files"])
        edges = [{e["source"], e["target"]} for e in graph["edges"]]
        for path, text in files.items():
            if path.endswith(".py"):
                ast.parse(text, path)  # No imported or executed code from the fixtures.
        labelled = set()
        for query, targets in questions:
            assert query not in seen and any("\u4e00" <= c <= "\u9fff" for c in query)
            seen.add(query)
            assert len(targets) == len(set(targets)) > 0
            assert set(targets) <= files.keys()
            labelled.update(targets)
            if len(targets) > 1:
                pairs += 1
                assert set(targets) in edges
        assert files.keys() - labelled
    assert languages == {"Python", "TypeScript"}
    assert len(seen) == 20 and pairs == 8


def test_full_v1_parity_including_file_order_and_per_case_predictions(report):
    original = eval_retrieval.evaluate()
    suite = report["suites"][0]
    assert suite["name"] == "v1"
    assert suite["projects"] == original["projects"] == 4
    assert suite["queries"] == original["queries"] == 16
    metrics = suite["metrics"]["full"]
    assert metrics == {"hit@1": 0.75, "recall@3": 0.8125, "mrr@8": 0.78125}
    assert metrics == {key: original[key] for key in metrics}
    full = [
        {
            "project": row["project"],
            "query": row["query"],
            "targets": row["targets"],
            **row["runs"]["full"],
        }
        for row in suite["cases"]
    ]
    assert full == original["cases"]


def test_each_mode_scores_the_same_labels_and_macro_averages(report):
    assert set(report) == {"suites"}
    assert [s["name"] for s in report["suites"]] == ["v1", "challenge"]
    for suite, projects in zip(
        report["suites"], (eval_retrieval.PROJECTS, ranking_cases.PROJECTS), strict=True
    ):
        assert set(suite) == {"name", "projects", "queries", "metrics", "cases"}
        assert suite["queries"] == len(suite["cases"])
        assert suite["projects"] == len(projects)
        assert set(suite["metrics"]) == MODES
        for case in suite["cases"]:
            files, labels = projects[case["project"]]
            assert set(case) == {"project", "query", "targets", "runs"}
            assert (case["query"], case["targets"]) in labels
            assert set(case["runs"]) == MODES
            for row in case["runs"].values():
                paths = row["retrieved"]
                assert len(paths) == len(set(paths)) <= 8 and set(paths) <= files.keys()
                assert set(row) == {"retrieved", "hit@1", "recall@3", "rr@8"}
                assert all(0 <= row[k] <= 1 for k in ("hit@1", "recall@3", "rr@8"))
        for mode, summary in suite["metrics"].items():
            assert set(summary) == {"hit@1", "recall@3", "mrr@8"}
            for metric, value in summary.items():
                key = "rr@8" if metric == "mrr@8" else metric
                total = sum(row["runs"][mode][key] for row in suite["cases"])
                assert value == pytest.approx(total / suite["queries"])


def ref(path):
    return {"path": path, "start": 1, "end": 2, "snippet": "one\ntwo"}


def test_deduplication_before_file_limit_and_partial_credit():
    files = {f"{i}.py": "one\ntwo\n" for i in range(10)}
    refs = [ref("0.py")] * 10 + [ref(p) for p in files]
    assert eval_ranking.score(files, ["1.py", "7.py"], refs) == {
        "retrieved": list(files)[:8],
        "hit@1": 0,
        "recall@3": 0.5,
        "rr@8": 0.5,
    }
    assert eval_ranking.score(files, ["7.py"], refs)["rr@8"] == 1 / 8
    assert eval_ranking.score(files, ["8.py"], refs)["rr@8"] == 0
    assert eval_ranking.score(files, ["1.py"], [ref("0.py")] * 20 + [ref("1.py")])["rr@8"] == 0
    assert eval_ranking.score(files, ["0.py"], []) == {
        "retrieved": [],
        "hit@1": 0,
        "recall@3": 0,
        "rr@8": 0,
    }


@pytest.mark.parametrize(
    "override",
    [
        {"path": "absent.py"},
        {"path": []},
        {"start": True},
        {"end": 2.0},
        {"start": 0},
        {"start": 2, "end": 1},
        {"end": 3},
        {"snippet": "one\ntwo\n"},
        {"snippet": "fabricated"},
    ],
)
def test_invalid_citations_rejected_even_after_eight_unique_files(override):
    files = {f"{i}.py": "one\ntwo\n" for i in range(9)}
    refs = [ref(p) for p in files] + [{**ref("0.py"), **override}]
    with pytest.raises(ValueError, match="citation"):
        eval_ranking.score(files, ["0.py"], refs)


@pytest.mark.parametrize("bad", [[], ["unlabelled.py"], ["a.py", "a.py"]])
def test_bad_ground_truth_rejected(bad):
    with pytest.raises(ValueError, match="targets"):
        eval_ranking.score({"a.py": "pass\n"}, bad, [])


def test_cli_exports_reproducible_offline_json_and_html(tmp_path, report):
    cli = Path(eval_ranking.__file__)
    destination = tmp_path / "嵌套 目录" / "lab"
    completed = subprocess.run(
        [sys.executable, str(cli), "--out-dir", str(destination), "--json"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    assert json.loads(completed.stdout) == report
    assert {p.name for p in destination.iterdir()} == {"retrieval-lab.html", "retrieval-lab.json"}
    metadata = destination / "retrieval-lab.json"
    page = destination / "retrieval-lab.html"
    assert json.loads(metadata.read_text(encoding="utf-8")) == report
    text = page.read_text(encoding="utf-8")
    assert "<html" in text.lower() and "RepoMind" in text and "Recall@3" in text
    assert "<script" not in text.lower() and 'src="https://' not in text
    outputs = (metadata.read_bytes(), page.read_bytes())
    eval_ranking.publish(report, destination)
    assert (metadata.read_bytes(), page.read_bytes()) == outputs
