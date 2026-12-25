"""Run three offline retrieval ablations on two fixed, synthetic text corpora."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]

from repomind import indexer  # noqa: E402

from scripts import eval_retrieval, ranking_cases  # noqa: E402

MODES = ("full", "body", "lexical")
REF_LIMIT = 20
FILE_LIMIT = 8


def score(files: dict[str, str], targets: list[str], refs: list[dict]) -> dict:
    """Validate every considered citation before de-duplicating by first file occurrence."""
    if (
        not targets
        or any(not isinstance(p, str) or p not in files for p in targets)
        or len(set(targets)) != len(targets)
    ):
        raise ValueError("Invalid benchmark targets")
    if not isinstance(refs, list):
        raise ValueError("Invalid retrieval result")
    sources = {}
    for ref in refs[:REF_LIMIT]:
        if not isinstance(ref, dict):
            raise ValueError("Invalid retrieval citation")
        path, start, end = ref.get("path"), ref.get("start"), ref.get("end")
        if not isinstance(path, str) or path not in files:
            raise ValueError("Unknown citation source")
        if path not in sources:
            sources[path] = files[path].splitlines()
        lines = sources[path]
        if (
            type(start) is not int
            or type(end) is not int
            or not (1 <= start <= end <= len(lines))
            or ref.get("snippet") != "\n".join(lines[start - 1 : end])
        ):
            raise ValueError("Invalid citation line range or snippet")

    paths = list(sources)[:FILE_LIMIT]
    gold = set(targets)
    rank = next((i for i, path in enumerate(paths, 1) if path in gold), None)
    return {
        "retrieved": paths,
        "hit@1": int(rank == 1),
        "recall@3": len(gold.intersection(paths[:3])) / len(gold),
        "rr@8": 1 / rank if rank else 0,
    }


def _suite(name: str, projects: dict) -> dict:
    cases = []
    for project, (source, questions) in projects.items():
        files = eval_retrieval.snapshot(source)
        index = indexer.build_index(files)
        for query, targets in questions:
            runs = {}
            for mode in MODES:
                result = indexer.diagnose(files, index, query, mode=mode, limit=REF_LIMIT)
                runs[mode] = score(files, targets, result["results"])
            cases.append(
                {"project": project, "query": query, "targets": list(targets), "runs": runs}
            )
    if not cases:
        raise ValueError("Cannot score an empty benchmark")
    metrics = {}
    for mode in MODES:
        # Macro averages: each task has one vote, including searches with no matches.
        rows = [case["runs"][mode] for case in cases]
        metrics[mode] = {
            "hit@1": sum(row["hit@1"] for row in rows) / len(rows),
            "recall@3": sum(row["recall@3"] for row in rows) / len(rows),
            "mrr@8": sum(row["rr@8"] for row in rows) / len(rows),
        }
    return {
        "name": name,
        "projects": len(projects),
        "queries": len(cases),
        "metrics": metrics,
        "cases": cases,
    }


def evaluate() -> dict:
    return {
        "suites": [
            _suite("v1", eval_retrieval.PROJECTS),
            _suite("challenge", ranking_cases.PROJECTS),
        ]
    }


def _write(path: Path, text: str) -> None:
    temporary = tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", newline="\n", delete=False
    )
    source = Path(temporary.name)
    try:
        with temporary:
            temporary.write(text)
        source.replace(path)
    finally:
        source.unlink(missing_ok=True)


def publish(report: dict, directory: Path) -> None:
    from scripts.ranking_report import render

    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    html = render(report)
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "retrieval-lab.json", encoded)
    _write(directory / "retrieval-lab.html", html)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir", type=Path, help="Write retrieval-lab.html and retrieval-lab.json"
    )
    parser.add_argument("--json", action="store_true", help="Print all per-task predictions")
    args = parser.parse_args(argv)
    try:
        report = evaluate()
        if args.out_dir:
            publish(report, args.out_dir)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Retrieval benchmark failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        for suite in report["suites"]:
            print(f"{suite['name']} ({suite['projects']} projects, {suite['queries']} queries)")
            for mode, values in suite["metrics"].items():
                print(
                    f"  {mode:8s}  hit@1={values['hit@1']:.4f}  "
                    f"recall@3={values['recall@3']:.4f}  MRR@8={values['mrr@8']:.4f}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
