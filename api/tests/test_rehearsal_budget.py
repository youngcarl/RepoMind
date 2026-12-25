"""Character-accurate comparisons with the actual edit allocator, independent of the HTTP layer."""

from copy import deepcopy
from itertools import permutations
from math import factorial

import pytest
from repomind import context_scope as scope
from repomind import flow, indexer, rehearsal


def case(files, order=None, pins=(), anchors=None):
    anchors = anchors or {}
    order = list(files) if order is None else order
    refs = [dict(path=p, start=anchors.get(p, 1)) for p in order]
    preview = dict(
        digest="d" * 64,
        evidence=[],
        pinned_windows=scope._reserved_windows(files, list(pins), refs),
    )
    return scope.Prepared(files, indexer.build_index(files), refs, preview)


def run(prepared, prompt="请协助优化下面的程序"):
    old = deepcopy(prepared)
    result = rehearsal.report(prepared, prompt)
    assert old == prepared and result == rehearsal.report(prepared, prompt)
    for plan in (result.baseline, result.alternative):
        if plan is None:
            continue
        paths = [r.path for r in plan.rows if not r.pinned]
        selected = flow._context(
            prepared.files, paths, prepared.refs, prepared.preview["pinned_windows"]
        )
        assert plan.characters == sum(map(len, selected.values())) <= 26000
        assert list(selected) == [r.path for r in plan.rows if r.state not in {"slots", "budget"}]
        assert [r.chosen for r in plan.rows] == [len(selected.get(r.path, "")) for r in plan.rows]
    return result


@pytest.mark.parametrize("amount,tail", [(249, 0), (250, 250), (251, 251), (4000, 4000)])
def test_minimum_remaining_chars_is_inclusive(amount, tail):
    files = {f"x{i}.txt": "测" * n for i, n in enumerate([11000, 11000, 4000 - amount, 4400])}
    r = run(case(files))
    last = r.baseline.rows[-1]
    assert last.chosen == tail
    assert (last.state, last.start, last.end) == (("trimmed", 1, 1) if tail else ("budget", 0, 0))


@pytest.mark.parametrize("pins", [(), ("0.txt",), ("1.txt", "2.txt")])
def test_best_over_all_native_orders_and_ties(pins):
    files = {
        f"{i}.txt": "x" * n for i, n in enumerate([11000, 8700, 10240, 4400, 1520, 350, 210, 110])
    }
    p = case(files, pins=pins)
    out = run(p)
    choices = [name for name in files if name not in pins][:6]
    assert out.permutations == factorial(len(choices))

    def score(paths):
        actual = flow._context(files, paths, p.refs, p.preview["pinned_windows"])
        return sum(actual.get(key) == files[key] for key in paths)

    best = max(permutations(choices), key=score)
    winner = out.alternative or out.baseline
    assert [r.path for r in winner.rows] == [*pins, *best]
    assert (score(choices) < score(best)) == bool(out.alternative)


def test_fixed_slots_and_unmatched_names():
    files = {f"{i}/foo.py": "def run_job(): return True\n" for i in range(8)}
    report = run(case(files, pins=list(files)[:2]), "更新 `run_job` 与 `not_here`")
    assert report.unresolved == 2 and not report.baseline.targets and report.alternative is None
    assert [r.state for r in report.baseline.rows] == ["whole"] * 6 + ["slots"] * 2


def test_anchor_moves_window_near_eof_and_keeps_target():
    files = {"long.py": "# comment\n" * 2200 + "def final_value():\n    return 83\n"}
    result = run(case(files, anchors={"long.py": 2201}), "更新 `final_value`")
    first = result.baseline.rows[0]
    assert (
        first.state == "window"
        and first.start == 1851
        and first.end == 2202
        and first.chosen == 3533
    )
    assert result.baseline.targets[0].editing == "full"


def test_last_target_outside_ranked_candidates_is_not_injected():
    files = {"main.py": "def hidden_value(): return 1\n"}
    result = run(case(files, order=[]), "核对 `hidden_value`")
    assert result.permutations == 1 and not result.baseline.rows and not result.alternative
    assert result.baseline.targets[0].editing == "none"


def test_priority_beats_more_unchanged_windows_and_respects_multibyte_characters():
    files = {
        "a.txt": "测" * 11000,
        "b.txt": "🙂" * 11000,
        "guard.py": "def audit_flag():\n" + "    # check\n" * 560 + "    return 1\n",
    }
    result = run(case(files), "检查 `audit_flag`")
    assert result.baseline.rows[-1].chosen == 4000
    assert result.baseline.targets[0].editing == "partial"
    assert result.alternative.targets[0].editing == "full"
    assert [r.path for r in result.alternative.rows] == ["a.txt", "guard.py", "b.txt"]


def test_duplicate_references_and_omission_limit():
    files = {"t.py": "def only_name(): return 1\n"}
    result = run(case(files, order=["t.py"] * 6), " ".join(f"`name_{i}`" for i in range(18)))
    assert result.omitted == 2 and result.unresolved == 16
    assert result.permutations == 1 and len(result.baseline.rows) == 1
