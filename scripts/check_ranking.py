"""Read-only promotion gate: no labelled file may fall in the full-mode top eight.

Release policy: rank 9 means "not retrieved". Corpus or label changes require manual
review of ranking_baseline.json. This command never regenerates accepted results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]

from scripts import eval_ranking, eval_retrieval, ranking_cases  # noqa: E402

BASELINE = Path(__file__).resolve().with_name("ranking_baseline.json")
TOP = 8
MISS = TOP + 1


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        _require(key not in result, f"duplicate JSON key in baseline: {key!r}")
        result[key] = value
    return result


def load_baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)


def _fingerprint(projects: dict) -> str:
    canonical = json.dumps(projects, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _suite_rows(name, projects, baseline, result):
    _require(
        isinstance(baseline, dict) and baseline.keys() == {"corpus_sha256", "cases"},
        f"{name}: malformed baseline suite",
    )
    _require(baseline["corpus_sha256"] == _fingerprint(projects), f"{name}: corpus changed")
    _require(
        isinstance(result, dict) and result.get("name") == name,
        f"{name}: missing, reordered or duplicate result suite",
    )
    labels = [
        (project, q, gold) for project, (_, questions) in projects.items() for q, gold in questions
    ]
    expected, actual = baseline["cases"], result.get("cases")
    for key, size in (("projects", len(projects)), ("queries", len(labels))):
        _require(type(result.get(key)) is int and result[key] == size, f"{name}: wrong {key} count")
    for key, cases in (("baseline", expected), ("report", actual)):
        _require(
            isinstance(cases, list) and len(cases) == len(labels),
            f"{name}: {key} case count mismatch",
        )
    seen = set()
    for i, ((project, query, targets), base, current) in enumerate(
        zip(labels, expected, actual, strict=True), 1
    ):
        tag = f"{name}#{i:02d} ({project})"
        _require((project, query) not in seen, f"{tag}: duplicate question")
        seen.add((project, query))
        _require(
            isinstance(base, dict) and base.keys() == {"project", "query", "ranks"},
            f"{tag}: malformed baseline case",
        )
        for case in (base, current):
            _require(
                isinstance(case, dict)
                and (case.get("project"), case.get("query")) == (project, query),
                f"{tag}: missing, reordered, duplicate or changed question",
            )
        files = projects[project][0]
        ranks = base["ranks"]
        _require(
            isinstance(ranks, dict)
            and bool(targets)
            and len(ranks) == len(targets)
            and ranks.keys() == set(targets)
            and ranks.keys() <= files.keys()
            and current.get("targets") == targets,
            f"{tag}: changed, duplicated or missing targets",
        )
        occupied = set()
        for path, rank in ranks.items():
            _require(
                type(rank) is int and (1 <= rank <= min(len(files), TOP) or rank == MISS),
                f"{tag} {path}: invalid baseline rank",
            )
            if rank != MISS:
                _require(rank not in occupied, f"{tag}: duplicate baseline rank {rank}")
                occupied.add(rank)
        runs = current.get("runs")
        full = runs.get("full") if isinstance(runs, dict) else None
        paths = full.get("retrieved") if isinstance(full, dict) else None
        _require(
            isinstance(paths, list)
            and len(paths) <= TOP
            and all(isinstance(p, str) and p in files for p in paths)
            and len(set(paths)) == len(paths),
            f"{tag}: invalid or duplicate full-mode results",
        )
        positions = {path: rank for rank, path in enumerate(paths, 1)}
        for path in targets:
            yield tag, path, ranks[path], positions.get(path, MISS)


def regressions(report: dict, baseline: dict) -> list[str]:
    """Compare individual target positions; aggregate scores cannot cancel a regression."""
    corpora = {"v1": eval_retrieval.PROJECTS, "challenge": ranking_cases.PROJECTS}
    _require(
        isinstance(baseline, dict)
        and baseline.keys() == {"schema", "suites"}
        and type(baseline["schema"]) is int
        and baseline["schema"] == 1,
        "unsupported or malformed ranking baseline",
    )
    expected = baseline["suites"]
    _require(
        isinstance(expected, dict) and expected.keys() == corpora.keys(), "baseline suites changed"
    )
    actual = report.get("suites") if isinstance(report, dict) else None
    _require(
        isinstance(actual, list) and len(actual) == len(corpora), "result suite count mismatch"
    )
    failures = []
    for (name, projects), suite in zip(corpora.items(), actual, strict=True):
        for tag, path, old, new in _suite_rows(name, projects, expected[name], suite):
            if new > old:
                failures.append(
                    f"{tag} {path}: {old} -> {new}" + (" (miss)" if new == MISS else "")
                )
    return failures


def main(argv=None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        baseline = load_baseline()
        failures = regressions(eval_ranking.evaluate(), baseline)
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, RecursionError) as exc:
        print(f"Ranking gate: manual review required: {exc}", file=sys.stderr)
        return 2
    if failures:
        print(
            "Ranking regressions (full, 9 = outside top 8):", *failures, sep="\n", file=sys.stderr
        )
        return 1
    rows = [row for suite in baseline["suites"].values() for row in suite["cases"]]
    print(
        f"Ranking gate passed: {len(rows)} queries, {sum(len(r['ranks']) for r in rows)} targets."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
