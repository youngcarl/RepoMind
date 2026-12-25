"""Coverage is measured on original code points, not line numbers or the generated diff."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from random import Random

import pytest
from repomind import materialize, sandbox
from repomind.evidence_map import hunks, span

_PATH = "文档/价格 对照.md"


def piece(source, text, pinned=False):
    return span(_PATH, source, source.index(text), text, pinned)


def summarize(old, new, windows=(), refs=()):
    base = {_PATH: old, "keep.md": "retained\n"}
    after = {**base, _PATH: new}
    patch = sandbox._patch(base, after)[1]
    assert materialize.apply_patch(base, patch) == after
    return hunks(base, patch, list(windows), list(refs))


@pytest.mark.parametrize(
    ("offset", "text", "coords"),
    [
        (0, "甲", (1, 1, 1, 1)),
        (1, "🙂\n", (1, 2, 1, 3)),
        (2, "\n\n", (1, 3, 2, 1)),
        (3, "\n", (2, 1, 2, 1)),
        (4, "工\t单e\u0301", (3, 1, 3, 5)),
        (5, "\t单e\u0301#\n尾", (3, 2, 4, 1)),
        (10, "\n", (3, 7, 3, 7)),
        (11, "尾", (4, 1, 4, 1)),
    ],
)
def test_span_uses_inclusive_codepoint_positions_and_utf8_digest(offset, text, coords):
    source = "甲🙂\n\n工\t单e\u0301#\n尾"
    start, sc, end, ec = coords
    assert span(_PATH, source, offset, text, pinned=True) == {
        "path": _PATH,
        "start": start,
        "end": end,
        "start_column": sc,
        "end_column": ec,
        "characters": len(text),
        "sha256": sha256(text.encode("utf-8")).hexdigest(),
        "pinned": True,
    }


@pytest.mark.parametrize(("source", "offset"), [("", 0), ("abc", 0), ("abc", 1), ("abc", 3)])
def test_empty_slices_do_not_invent_character_positions(source, offset):
    assert span(_PATH, source, offset, "") == {
        "path": _PATH,
        "start": 0,
        "end": 0,
        "start_column": 0,
        "end_column": 0,
        "characters": 0,
        "sha256": sha256(b"").hexdigest(),
        "pinned": False,
    }


@pytest.mark.parametrize(
    ("offset", "text"),
    [
        (-1, ""),
        (4, ""),
        (True, "b"),
        (2.0, "c"),
        (0, "b"),
        (1, "bc\n"),
        (3, "c"),
        (0, b"abc"),
    ],
)
def test_reject_negative_wrapped_or_mismatched_spans(offset, text):
    with pytest.raises(ValueError):
        span(_PATH, "abc", offset, text)


def test_only_removed_lines_count_and_a_missing_lf_is_partial():
    old = "before\n收费🙂\nafter\n"
    new = "before\n更新\n补充\nafter\n"
    edit = [piece(old, "收费🙂")]
    refs = [piece(old, "before\n"), piece(old, "after\n")]
    assert summarize(old, new, edit, refs) == [
        {
            "path": _PATH,
            "index": 1,
            "base_start": 1,
            "base_lines": 3,
            "result_start": 1,
            "result_lines": 4,
            "removed": 1,
            "added": 2,
            "insert_only": False,
            "edit_coverage": "partial",
            "retrieval_coverage": "none",
        }
    ]
    edit.append(piece(old, "\nafter"))
    refs.append(piece(old, "收"))
    (result,) = summarize(old, new, edit, refs)
    assert result["edit_coverage"] == "full"
    assert result["retrieval_coverage"] == "partial"


def test_out_of_order_adjacent_and_overlapping_spans_cover_only_their_union():
    old = "before\nalpha\nbridge\nβeta\nafter\n"
    new = "before\nLEFT\nbridge\nRIGHT\nafter\n"
    windows = [piece(old, x) for x in ("βe", "ta\n", "pha\n", "alpha", "pha\n", "alp")]
    refs = [piece(old, x) for x in ("alpha\n", "βe", "βe", "a\nafter")]
    original = deepcopy((windows, refs))
    (row,) = summarize(old, new, windows, refs)
    assert row["removed"] == row["added"] == 2
    assert (row["edit_coverage"], row["retrieval_coverage"]) == ("full", "partial")
    assert (windows, refs) == original
    # Same text on a different file cannot supply a missing code point.
    refs.append(span("other.md", old, 0, old))
    assert summarize(old, new, refs)[0]["edit_coverage"] == "partial"


def test_repeated_source_uses_the_exact_slice_not_the_first_text_match():
    old = "x\nfirst\nx\nsecond\n"
    new = "x\nfirst\ny\nsecond\n"
    (row,) = summarize(old, new, [span(_PATH, old, 0, "x\n")], [span(_PATH, old, 8, "x\n")])
    assert (row["edit_coverage"], row["retrieval_coverage"]) == ("none", "full")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AB\n", "full"),
        ("CD", "full"),
        ("\nC", "full"),
        ("AB", "none"),
        ("D\n", "none"),
        ("", "none"),
    ],
)
def test_insertion_point_accepts_either_window_edge_or_interior(text, expected):
    old = "AB\nCD\n"
    (row,) = summarize(old, "AB\ninsert\nCD\n", [piece(old, text)])
    assert row["insert_only"] and row["removed"] == 0 and row["added"] == 1
    assert row["edit_coverage"] == expected and row["retrieval_coverage"] == "none"


def test_distinct_insertion_sites_in_one_hunk_include_bof_and_eof():
    old = "a\nb\nc\n"
    new = "start\na\nb\nleft\nright\nc\nend\n"
    windows = [piece(old, "a"), piece(old, "c\n")]
    (row,) = summarize(old, new, windows, [piece(old, "b\n")])
    assert row["insert_only"] and row["added"] == 4 and row["removed"] == 0
    assert (row["edit_coverage"], row["retrieval_coverage"]) == ("full", "partial")


def test_mixed_insertions_do_not_require_new_content_or_unmodified_context():
    old = "old\nanchor\nend\n"
    (row,) = summarize(
        old, "new\nanchor\nextra\nend\n", [piece(old, "old\n")], [piece(old, "end\n")]
    )
    assert not row["insert_only"] and row["removed"] == 1 and row["added"] == 2
    assert (row["edit_coverage"], row["retrieval_coverage"]) == ("full", "none")


def test_explicit_empty_file_window_is_different_from_no_source_window():
    blank = span(_PATH, "", 0, "", pinned=True)
    (row,) = summarize("", "created", [blank])
    assert row["insert_only"] and row["base_start"] == row["result_start"] == 1
    assert row["base_lines"] == 0 and row["result_lines"] == 1
    assert row["edit_coverage"] == "full" and row["retrieval_coverage"] == "none"
    (deleted,) = summarize("created", "", [piece("created", "created")])
    assert deleted["base_start"] == deleted["result_start"] == 1
    assert deleted["base_lines"] == deleted["removed"] == 1
    assert deleted["result_lines"] == deleted["added"] == 0
    assert not deleted["insert_only"] and deleted["edit_coverage"] == "full"


def test_multiple_files_shifted_hunks_literal_headers_and_missing_final_lf():
    gap = "".join(f"gap{i}\n" for i in range(10))
    old = "-- a/ghost.py\n@@ -1 +1 @@\n\\ No newline at end of file\n" + gap + "tail"
    new = "++ b/ghost.py\ninserted\n@@ -1 +1 @@\n\\ No newline at end of file\n" + gap + "END\n"
    base = {_PATH: old, "a.py": "first"}
    after = {_PATH: new, "a.py": "last"}
    patch = sandbox._patch(base, after)[1]
    assert materialize.apply_patch(base, patch) == after
    data = hunks(base, patch, [piece(old, "tail")], [piece(old, "-- a/ghost.py\n")])
    assert [(r["path"], r["index"], r["base_start"], r["result_start"]) for r in data] == [
        ("a.py", 1, 1, 1),
        (_PATH, 1, 1, 1),
        (_PATH, 2, 11, 12),
    ]
    assert [(r["removed"], r["added"]) for r in data] == [(1, 1), (1, 2), (1, 1)]
    assert [(r["edit_coverage"], r["retrieval_coverage"]) for r in data] == [
        ("none", "none"),
        ("none", "full"),
        ("full", "none"),
    ]


def test_missing_final_lf_on_context_is_not_mistaken_for_a_deletion():
    old = "one\ntail"
    (row,) = summarize(old, "two\ntail", [piece(old, "tail")], [piece(old, "one\n")])
    assert (row["removed"], row["added"]) == (1, 1)
    assert (row["edit_coverage"], row["retrieval_coverage"]) == ("none", "full")


@pytest.mark.parametrize(
    "patch",
    [
        None,
        "",
        "invalid\n",
        "--- a/one.py\n+++ b/one.py\n@@ -1,2 +1 @@\n-old\n+new\n",
        "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-old\n+new\ntrailing\n",
        "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n\\ No newline at end of file\n",
        "--- a/../oops.py\n+++ b/../oops.py\n@@ -1 +1 @@\n-old\n+new\n",
    ],
)
def test_invalid_diff_framing_does_not_produce_partial_evidence(patch):
    with pytest.raises(ValueError):
        hunks({"one.py": "old\n"}, patch, [], [])


def test_reference_oracle_for_arbitrary_overlapping_windows():
    rng = Random(785)
    source = "前缀\nold-🙂\nunchanged\n另一行\nend"
    removed = set()
    for text in ("old-🙂\n", "另一行\n"):
        i = source.index(text)
        removed.update(range(i, i + len(text)))
    base = {_PATH: source}
    patch = sandbox._patch(base, {_PATH: "前缀\n新\nunchanged\nlast\nend"})[1]
    for _ in range(100):
        spans = []
        covered = set()
        for _ in range(rng.randrange(8)):
            left, right = sorted(rng.choices(range(len(source) + 1), k=2))
            spans.append(span(_PATH, source, left, source[left:right]))
            covered.update(range(left, right))
        expected = "full" if covered >= removed else "partial" if covered & removed else "none"
        (row,) = hunks(base, patch, spans, spans[::-1])
        assert row["edit_coverage"] == row["retrieval_coverage"] == expected


def test_insertion_boundary_oracle_for_overlapping_disjoint_and_empty_windows():
    rng = Random(7821)
    old = "aa\nbb\ncc\ndd\n"
    new = "intro\naa\nbb\ninsert\nsecond\ncc\ndd\nend\n"
    patch = sandbox._patch({_PATH: old}, {_PATH: new})[1]
    points = {0, old.index("cc"), len(old)}
    for _ in range(80):
        windows = []
        covered = set()
        for _ in range(rng.randrange(7)):
            left, right = sorted(rng.choices(range(len(old) + 1), k=2))
            windows.append(span(_PATH, old, left, old[left:right]))
            if left != right:
                covered.update(range(left, right + 1))
        expected = "full" if covered >= points else "partial" if covered & points else "none"
        (row,) = hunks({_PATH: old}, patch, windows, [])
        assert row["edit_coverage"] == expected


@pytest.mark.parametrize(
    ("old", "new", "expected"), [("last", "last\n", "full"), ("last\n", "last", "partial")]
)
def test_only_the_original_lf_contributes_to_coverage(old, new, expected):
    (row,) = summarize(old, new, [piece(old, "last")])
    assert row["edit_coverage"] == expected
    assert row["removed"] == row["added"] == 1 and not row["insert_only"]


def test_many_hunks_reuse_one_line_index(monkeypatch):
    before = [f"line-{i}\n" for i in range(1000)]
    after = before.copy()
    for i in range(5, len(after), 10):
        after[i] = f"replacement-{i}\n"
    source = "".join(before)
    patch = sandbox._patch({_PATH: source}, {_PATH: "".join(after)})[1]
    original = sandbox._lines
    scans = []

    def counted(text):
        scans.append(len(text))
        return original(text)

    monkeypatch.setattr(sandbox, "_lines", counted)
    rows = hunks({_PATH: source}, patch, [span(_PATH, source, 0, source)], [])
    assert len(rows) == 100 and scans == [len(source)]
    assert all(
        row["edit_coverage"] == "full" and row["retrieval_coverage"] == "none" for row in rows
    )
