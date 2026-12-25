"""Baseline ownership: independent edit scripts and the original evidence contract."""

from random import Random

import pytest
from repomind import materialize, sandbox
from repomind.evidence_map import LineCoverage, TouchIndex, hunks, span

PATH = "示例/金额.py"


def check(base, new):
    _, patch = sandbox._patch(base, new)
    assert materialize.apply_patch(base, patch) == new
    index = TouchIndex()
    measured = hunks(base, patch, [], [], touches=index)
    assert measured == hunks(base, patch, [], [])
    return index, measured


def test_neighbor_replacement_does_not_credit_surrounding_symbols():
    old = "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n"
    new = old.replace("b\n", "一\n二\n").replace("e\n", "e\n插入\n")
    index, summary = check({PATH: old}, {PATH: new})
    assert len(summary) == 1
    for target in [[(1, 1)], [(3, 5)], [(6, 10)], [(1, 1), (3, 5), (7, 10)]]:
        assert index.matches(PATH, "s", target) == []
    for target in [[(1, 2)], [(5, 6)], [(3, 5), (6, 7)], [(2, 3), (5, 6)]]:
        assert index.matches(PATH, "s", target) == [1]


@pytest.mark.parametrize("at", range(5))
def test_insertions_across_chunk_seams_are_internal_not_at_outer_boundaries(at):
    rows = ["甲\n", "乙\n", "丙\n", "丁\n"]
    new = rows[:at] + ["new\n", "more\n"] + rows[at:]
    index, _ = check({PATH: "".join(rows)}, {PATH: "".join(new)})
    assert index.matches(PATH, None, []) == [1]
    assert index.matches(PATH, "f", [(1, 2), (3, 4)]) == ([1] if at in (1, 2, 3) else [])
    assert index.matches(PATH, "f", [(1, 2), (4, 4)]) == ([1] if at == 1 else [])
    assert index.matches(PATH, "g", [(3, 4)]) == ([1] if at == 3 else [])


def test_empty_and_unterminated_files_and_header_shaped_body_rows():
    empty = "empty.py"
    index, summary = check(
        {empty: "", PATH: "-- a/file.py\nstart\nend"},
        {empty: "hello", PATH: "++ b/file.py\nstart\n尾"},
    )
    assert len(summary) == 2
    assert index.matches(empty, None, []) == [1]
    assert index.matches(empty, "absent", []) == []
    assert index.matches(PATH, "s", [(2, 2)]) == []
    assert index.matches(PATH, "s", [(1, 1), (3, 3)]) == [1]
    assert index.matches("unrelated", None, []) == []


def test_three_distinct_stage_masks_do_not_reuse_edit_as_repair():
    source = "a\nb\nc\n"
    coverage = LineCoverage(
        source, [], [span(PATH, source, 0, "a")], [span(PATH, source, 0, source)]
    )
    assert coverage.measure([(1, 3)]) == ("none", "partial", "full")


def test_generated_scripts_match_independent_changed_line_and_cursor_sets():
    rng = Random(7407)
    for _ in range(90):
        before = {}
        after = {}
        cases = {}
        for path in [PATH, "other.py"]:
            old = [f"line{i} 金额\n" for i in range(54)]
            new = []
            rows = []
            # With unique unchanged anchors, these operations have unambiguous
            # original line positions. Each gap > 6 forces a separate hunk.
            for k, number in enumerate([2, 13, 25, 36, 48], 1):
                kind = rng.choice(["insert", "replace", "delete"])
                rows.append((number, kind, k))
            changes = {n: mode for n, mode, _ in rows}
            for n, line in enumerate(old, 1):
                kind = changes.get(n)
                if kind not in ("delete", "replace"):
                    new.append(line)
                if kind in ("insert", "replace"):
                    new.append(f"修正🙂{n}\n")
            before[path] = "".join(old)
            after[path] = "".join(new)
            cases[path] = rows
        index, summary = check(before, after)
        assert len(summary) == 10
        for path, ops in cases.items():
            assert index.matches(path, None, []) == [1, 2, 3, 4, 5]
            for _ in range(8):
                lines = set(rng.sample(range(1, 55), rng.randrange(1, 55)))
                want = [
                    k for n, kind, k in ops if n in lines and (kind != "insert" or n + 1 in lines)
                ]
                assert index.matches(path, "s", [(n, n) for n in lines]) == want
