"""Replay six hypothetical planner orders using only the public synthetic payment fixture."""

import sys
from itertools import permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "api")]

from rehearsal_qa import FILES, PROMPT, TARGET  # noqa: E402
from repomind import context_scope, flow, rehearsal, snapshots  # noqa: E402


def run(pins):
    p = context_scope.prepare(
        files=FILES,
        revision=snapshots.digest(FILES),
        repo_id="fixture",
        workspace="example",
        actor="owner",
        prompt=PROMPT,
        provider="openai",
        model="fixture",
        route_id="example",
        excluded_paths=[],
        pinned_paths=pins,
    )
    result = rehearsal.report(p, PROMPT)
    paths = list(dict.fromkeys(r["path"] for r in p.refs if r["path"] not in pins))
    assert len(paths) == 3 - len(pins)
    actual = {}
    for order in permutations(paths):
        sources = flow._context(FILES, order, p.refs, p.preview.get("pinned_windows", ()))
        actual[order] = {k: len(v) for k, v in sources.items()}
        assert sum(actual[order].values()) == 26000
    assert len(actual) == result.permutations
    for plan in [result.baseline, result.alternative]:
        if not plan:
            continue
        order = tuple(row.path for row in plan.rows if not row.pinned)
        assert actual[order] == {r.path: r.chosen for r in plan.rows}
        (target,) = plan.targets
        assert target.path == TARGET and target.planning == "partial"
        expected = "full" if actual[order][TARGET] == len(FILES[TARGET]) else "partial"
        assert target.editing == expected
    wins = sum(a[TARGET] == len(FILES[TARGET]) for a in actual.values())
    assert wins == (2 if pins else 4)
    assert result.baseline.characters == 26000
    assert actual[tuple(paths)][TARGET] == (7397 if pins else 4162)
    if pins:
        assert result.alternative is None
    else:
        assert result.alternative.targets[0].editing == "full"
        assert result.alternative.characters == 26000
    print(
        f"pinned={bool(pins)}; final_guard complete in {wins}/{len(actual)} orders; native budget 26000"
    )


if __name__ == "__main__":
    run([])
    run([TARGET])
