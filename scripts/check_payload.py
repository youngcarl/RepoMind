"""Cross-check the JSON budget meter against independently serialized synthetic messages."""

import sys
from itertools import permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "api")]

from payload_qa import CASES, PINS, PROMPT, bounds, files_for  # noqa: E402
from repomind import context_scope, rehearsal, snapshots  # noqa: E402


def run(name, lines, expected):
    files = files_for(lines)
    pins = [] if name == "rescue" else PINS
    prompt = "复核支付规则表 alpha beta alpha beta alpha beta gamma zeta。" if not pins else PROMPT
    p = context_scope.prepare(
        files=files,
        revision=snapshots.digest(files),
        repo_id="fixture",
        workspace="example",
        actor="owner",
        prompt=prompt,
        provider="openai",
        model="fixture",
        route_id="example",
        excluded_paths=[],
        pinned_paths=pins,
    )
    r = rehearsal.report(p, prompt)
    assert [row.path for row in r.baseline.rows] == list(files)
    assert r.baseline.payload.state == expected
    orders = {
        (*pins, *order): bounds(files, [*pins, *order], prompt)
        for order in permutations(k for k in files if k not in pins)
    }
    assert len(orders) == r.permutations

    def verify(plan):
        assert plan.characters == 26000
        assert plan.payload.model_dump() == orders[tuple(row.path for row in plan.rows)]
        b = plan.payload
        print(
            f"{name:<8} {b.source_json:>6} source JSON / {b.edit_min}-{b.edit_max} edit ({b.state})"
        )

    verify(r.baseline)
    if name == "rescue":
        assert r.alternative is not None and r.alternative.payload.state == "fits"
        verify(r.alternative)
        assert r.alternative.rows[-1].state == "budget"
        # In this fixture no named references match. Each order fills exactly two
        # complete windows. Choose the first safe order, not a hand-picked one.
        first = next(order for order, report in orders.items() if report["state"] == "fits")
        assert tuple(row.path for row in r.alternative.rows) == first
    else:
        assert r.alternative is None


if __name__ == "__main__":
    for case in CASES:
        run(*case)
