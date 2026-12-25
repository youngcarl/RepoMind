"""Conservative, read-only transplant decisions. No worker, repository execution or Git."""

from __future__ import annotations

from itertools import permutations
from random import Random

import pytest
from repomind import indexer, materialize, sandbox
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.snapshots import digest
from repomind.transplant import preview

_PATH = "目录/价格 对照.md"
_LEFT = "old-left\nA\nB\nshared\n"
_LEFT_NEW = _LEFT.replace("old-left", "new-left\ninserted")
_RIGHT = "shared\nX\nY\nold-right\n"
_RIGHT_NEW = _RIGHT.replace("old-right", "new-right")
_GAP = "".join(f"gap{i}\n" for i in range(10))
_BASE = _LEFT + _GAP + _RIGHT
_AFTER = _LEFT_NEW + _GAP + _RIGHT_NEW


def inspect(base, after, target, *, status, expected=None):
    original = base.copy(), after.copy(), target.copy()
    _, patch = sandbox._patch(base, after)
    result = preview(base, patch, target)
    assert (base, after, target) == original
    assert result["status"] == status, result["files"]
    assert [f["path"] for f in result["files"]] == sorted(
        path for path in base if base[path] != after[path]
    )
    if status == "ready":
        assert expected is not None
        # The emitted diff is canonical for the TARGET, not the old baseline.
        assert materialize.apply_patch(target, result["diff"]) == expected
        assert result["result_revision"] == digest(expected)
        assert result["checks"] and not any(c["status"] == "failed" for c in result["checks"])
    else:
        assert result["diff"] == "" and result["result_revision"] is None
    if status == "blocked":
        # Independent snapshot reconstruction can fail after the per-file gates pass.
        assert result["reason"] and result["checks"]
    return result


def single(old, new, target, status, expected=None):
    def snapshot(text):
        return {_PATH: text, "README.md": "keep\n"}

    result = inspect(
        snapshot(old),
        snapshot(new),
        snapshot(target),
        status=status,
        expected=snapshot(expected) if expected is not None else None,
    )
    (file,) = result["files"]
    return file


def details(file):
    return [
        (h["base_line"], h["target_line"], h["status"], h["before_lines"], h["after_lines"])
        for h in file["hunks"]
    ]


def test_sample_changes_keep_unrelated_target_only_files_and_are_reproducible():
    base = SAMPLE_FILES.copy()
    after, patch = sandbox.validate_edits(base, SAMPLE_EDITS)
    target = {**base, "notes/branch.md": "target-only\n"}
    expected = {**after, "notes/branch.md": "target-only\n"}
    ready = inspect(base, after, target, status="ready", expected=expected)
    assert {f["status"] for f in ready["files"]} == {"exact"}
    assert ready["diff"] == patch and ready["result_revision"] != digest(after)
    assert ready == preview(base, patch, dict(reversed(list(target.items()))))
    done = inspect(base, after, expected, status="already_applied")
    assert {f["status"] for f in done["files"]} == {"already_applied"}


def test_whole_file_identity_wins_even_when_both_images_repeat():
    image = "old\nanchor-1\nanchor-2\nanchor-3\n"
    old = image + _GAP + image + _GAP + image.replace("old", "new")
    new = old.replace("old", "new", 1)
    original = single(old, new, old, "ready", new)
    assert original["status"] == "exact"
    assert details(original) == [(1, 1, "exact", 4, 4)]
    complete = single(old, new, new, "already_applied")
    assert details(complete) == [(1, 1, "already_applied", 4, 4)]
    drift = single(old, new, old + "trailer\n", "conflict")
    assert details(drift) == [(1, None, "ambiguous", 4, 4)]


def test_coordinates_are_in_the_target_before_any_pending_splice():
    prefixed = "one\ntwo\n"
    file = single(_BASE, _AFTER, prefixed + _BASE, "ready", prefixed + _AFTER)
    assert file["status"] == "relocated"
    assert details(file) == [(1, 3, "relocated", 4, 5), (15, 17, "relocated", 4, 4)]
    # The applied first hunk now has five lines. The second starts at 18, not 17.
    partial = prefixed + _LEFT_NEW + _GAP + _RIGHT
    file = single(_BASE, _AFTER, partial, "ready", prefixed + _AFTER)
    assert details(file) == [(1, 3, "already_applied", 4, 5), (15, 18, "relocated", 4, 4)]
    done = single(_BASE, _AFTER, prefixed + _AFTER, "already_applied")
    assert details(done) == [(1, 3, "already_applied", 4, 5), (15, 18, "already_applied", 4, 4)]
    assert details(single(_BASE, _AFTER, _AFTER, "already_applied"))[-1] == (
        15,
        16,
        "already_applied",
        4,
        4,
    )


def test_same_coordinate_but_target_drift_and_already_applied_hunk():
    gap = _GAP.replace("gap5", "target note")
    target = _LEFT + gap + _RIGHT_NEW
    file = single(_BASE, _AFTER, target, "ready", _LEFT_NEW + gap + _RIGHT_NEW)
    assert file["status"] == "relocated"
    assert details(file) == [(1, 1, "exact", 4, 5), (15, 15, "already_applied", 4, 4)]


def test_adjacent_windows_are_not_overlapping_and_can_merge_in_the_new_diff():
    target = _LEFT + _RIGHT
    file = single(_BASE, _AFTER, target, "ready", _LEFT_NEW + _RIGHT_NEW)
    assert details(file) == [(1, 1, "exact", 4, 5), (15, 5, "relocated", 4, 4)]


@pytest.mark.parametrize(
    "target",
    [
        _RIGHT + _GAP + _LEFT,  # crossed before images
        _RIGHT_NEW + _GAP + _LEFT,  # crossed even if one was applied
        _LEFT + _RIGHT.removeprefix("shared\n"),  # same boundary line used twice
        _LEFT_NEW + _RIGHT.removeprefix("shared\n"),  # overlap only visible at postimage length
    ],
)
def test_crossed_or_overlapping_windows_invalidate_both_blocks(target):
    file = single(_BASE, _AFTER, target, "conflict")
    assert file["status"] == "conflict"
    assert [h["status"] for h in file["hunks"]] == ["overlap", "overlap"]


def test_two_distinct_base_hunks_cannot_consume_the_same_unique_target_span():
    atom = "A\nB\nC\nold\nD\nE\nF\n"
    base = atom + _GAP + atom
    file = single(base, base.replace("old", "new"), atom, "conflict")
    assert [h["status"] for h in file["hunks"]] == ["overlap", "overlap"]


@pytest.mark.parametrize(
    ("before", "after", "target"),
    [
        ("old\n", "new\n", "old\nold\n"),
        ("old\n", "new\n", "new\nnew\n"),
        ("old\n", "new\n", "old\nnew\n"),
        ("old\n", "new\n", "new\nold\n"),
        ("x\nx\n", "y\ny\n", "x\nx\nx\n"),  # overlapping occurrences
        ("x\nx\n", "y\ny\n", "y\ny\ny\n"),
        ("x\n", "y\n", "x\n" * sandbox.MAX_FILE_LINES),
        ("old\n", "extra\nold\n", "prefix\nextra\nold\n"),  # before nested in after
    ],
)
def test_never_prefers_nearest_or_first_candidate(before, after, target):
    file = single(before, after, target, "conflict")
    assert file["status"] == "conflict"
    assert len(file["hunks"]) == 1
    assert file["hunks"][0]["status"] == "ambiguous"
    assert file["hunks"][0]["target_line"] is None


@pytest.mark.parametrize(
    ("before", "after", "target"),
    [
        ("price\n", "fee\n", "xprice\n"),
        ("price\n", "fee\n", "price \n"),
        ("price\n", "fee\n", "PRICE\n"),
        ("price\n", "fee\n", "price"),
        ("price", "fee", "price\n"),
        ("price\n", "fee\n", "fee"),
        ("price\n", "fee\n", "price\t\n"),
        ("café\n", "other\n", "cafe\u0301\n"),
        ("a\nold\nb\n", "a\nnew\nb\n", "a\nold\nB\n"),
        ("a\nold\nb\n", "a\nnew\nb\n", "A\nnew\nb\n"),
        ("old\n", "new", "prefix\nold\nkeep\n"),  # no joining the next unrelated line
        ("", "new\n", "prefix\nnew\n"),
        ("old\n", "", "old\nsuffix\n"),
    ],
)
def test_literal_lines_and_entire_context_are_required(before, after, target):
    file = single(before, after, target, "conflict")
    assert file["hunks"][0]["status"] == "changed"


@pytest.mark.parametrize(
    ("before", "after"), [("", "new\n"), ("old\n", ""), ("", "new"), ("old", "")]
)
def test_empty_images_allowed_only_with_known_file_identity(before, after):
    current = single(before, after, before, "ready", after)
    applied = single(before, after, after, "already_applied")
    sizes = (int(bool(before)), int(bool(after)))
    assert details(current) == [(1, 1, "exact", *sizes)]
    assert details(applied) == [(1, 1, "already_applied", *sizes)]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("old\n", "new"),
        ("old", "new\n"),
        ("old", "new"),
        ("old\n", "old"),
        ("old", "old\n"),
        ("line\nold\nlast", "line\nnew\nlast"),
        (
            "-- a/ghost.py\n@@ -1 +1 @@\n\\ No newline at end of file\nlast",
            "++ b/ghost.py\n@@ -1 +1 @@\n\\ No newline at end of file\nlast",
        ),
    ],
)
def test_eof_changes_unicode_path_and_header_lookalikes_are_lossless(before, after):
    prefix = "分支保留\n"
    moved = single(before, after, prefix + before, "ready", prefix + after)
    assert moved["hunks"][0]["target_line"] == 2
    done = single(before, after, prefix + after, "already_applied")
    assert done["hunks"][0]["status"] == "already_applied"


def test_any_conflict_suppresses_all_files_even_if_other_files_are_ready():
    base = {name + ".md": "old\n" for name in "dcba"}
    after = {path: "new\n" for path in base}
    target = {"a.md": "old\n", "B.md": "old\n", "c.md": "other\n", "d.md": "new\n"}
    result = inspect(base, after, target, status="conflict")
    assert [f["status"] for f in result["files"]] == [
        "exact",
        "missing",
        "conflict",
        "already_applied",
    ]
    assert details(result["files"][1]) == [(1, None, "missing", 1, 1)]
    assert details(result["files"][2]) == [(1, None, "changed", 1, 1)]


def test_partly_applied_multifile_patch_does_not_repeat_finished_work():
    base = {"a.md": "old\n", "b.md": "old\n"}
    after = {"a.md": "new\n", "b.md": "new\n"}
    target = {"a.md": "new\n", "b.md": "branch\nold\n"}
    merged = {"a.md": "new\n", "b.md": "branch\nnew\n"}
    result = inspect(base, after, target, status="ready", expected=merged)
    assert sandbox.changed_paths(result["diff"]) == ["b.md"]


def test_even_originally_valid_python_can_be_blocked_in_new_surroundings():
    base = {"run.py": "value = 1\n"}
    after = {"run.py": "from __future__ import annotations\n"}
    assert all(c["status"] != "failed" for c in sandbox.verify(base, after))
    result = inspect(base, after, {"run.py": "other = 2\nvalue = 1\n"}, status="blocked")
    assert result["files"][0]["status"] == "relocated"
    assert any(c["name"] == "Python 语法" and c["status"] == "failed" for c in result["checks"])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("valid = 1\n", "valid = (\n"),
        ("def test_old():\n    pass\n", "def test_new():\n    pass\n"),
    ],
)
def test_exact_file_match_is_not_a_static_verification_bypass(old, new):
    base = {"test_example.py": old}
    result = inspect(base, {"test_example.py": new}, base.copy(), status="blocked")
    assert any(c["status"] == "failed" for c in result["checks"])


@pytest.mark.parametrize(
    "patch",
    [
        "",
        None,
        "invalid\n",
        "--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-input-not-in-base\n+new\n",
        "--- a/a.md\n+++ b/a.md\n@@ -1,1 +1,1 @@\n-old\n+new\n",
        "--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-old\n+new",
        "--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n\\ No newline at end of file\n",
    ],
)
def test_invalid_patch_is_rejected_before_target_classification(patch):
    with pytest.raises(ValueError):
        preview({"a.md": "old\n"}, patch, {"a.md": "new\n"})


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"a.md": "old\r\n"},
        {"a.md": b"old\n"},
        {"a.md": "old\n", "unused.md": "\x00"},
        {"a.md": "old\n", "../not.md": "unsafe"},
        {"a.md": "old\n", "A.md": "alias"},
        {"a.md": "old\n", "other.bin": "unknown"},
        {"a.md": "old\n", "extra.md": "long" * 600},
    ],
)
def test_snapshot_validation_includes_both_untouched_and_target_only_files(bad):
    base = {"a.md": "old\n"}
    patch = sandbox._patch(base, {"a.md": "new\n"})[1]
    with pytest.raises(ValueError):
        preview(bad, patch, base)
    with pytest.raises(ValueError):
        preview(base, patch, bad)


def test_exact_limit_for_changed_line_count_and_first_rejected_line():
    old, new = "old\n", "new\nadded\n"
    prefix = "pad\n" * (sandbox.MAX_FILE_LINES - 2)
    single(old, new, prefix + old, "ready", prefix + new)
    single(old, new, "more\n" + prefix + old, "blocked")
    # Distinguish an already invalid target from a valid target with an oversized result.
    with pytest.raises(ValueError):
        single(old, new, "more\nagain\n" + prefix + old, "blocked")


def _padding(length):
    blocks, extra = divmod(length, 1024)
    return ("p" * 1023 + "\n") * blocks + ("r" * (extra - 1) + "\n" if extra else "")


def test_multibyte_replacement_must_fit_after_relocation():
    before, after = "x\n", "界\n"
    room = indexer.MAX_FILE_BYTES - len(after.encode())
    filler = _padding(room)
    single(before, after, filler + before, "ready", filler + after)
    single(before, after, _padding(room + 1) + before, "blocked")


def test_total_snapshot_growth_is_checked_across_unchanged_files():
    base, after = {"edit.md": "x\n"}, {"edit.md": "xy\n"}
    total = indexer.MAX_SOURCE_BYTES
    size = indexer.MAX_FILE_BYTES
    target = {f"unchanged{i}.md": _padding(size) for i in range(total // size - 1)}
    target.update(base)
    target["rest.md"] = _padding(size - 2)
    assert sum(map(len, target.values())) == total
    inspect(base, after, target, status="blocked")


def test_dropping_the_last_nonempty_content_would_make_the_snapshot_invalid():
    base = {"empty.md": "old\n", "unrelated.md": "elsewhere\n"}
    after = {**base, "empty.md": ""}
    inspect(base, after, {"empty.md": "old\n"}, status="blocked")


def test_canonical_reemission_cannot_exceed_patch_budget_on_new_context():
    base = {"edit.md": "old\n"}
    # A relocated hunk includes three extra context lines in the new canonical diff.
    after = {"edit.md": _padding(sandbox.MAX_PATCH_BYTES - 256)}
    _, patch = sandbox._patch(base, after)
    assert len(patch.encode()) < sandbox.MAX_PATCH_BYTES
    target = {"edit.md": ("t" * 200 + "\n") * 3 + "old\n"}
    result = inspect(base, after, target, status="blocked")
    assert result["files"][0]["status"] == "relocated"
    assert any(c["status"] == "failed" for c in result["checks"])


def test_four_window_permutations_mark_exactly_the_hunks_involved_in_inversions():
    # Seven-line windows have three unchanged lines surrounding each replacement.
    old = [f"{i}a\n{i}b\n{i}c\nold{i}\n{i}d\n{i}e\n{i}f\n" for i in range(4)]
    new = [text.replace("old", "new") for text in old]
    base, after = _GAP.join(old), _GAP.join(new)
    indices = tuple(range(4))
    for order in permutations(indices):
        target = "prefix\n" + "".join(new[i] if i % 2 else old[i] for i in order)
        expected = "prefix\n" + "".join(new)
        file = single(base, after, target, "ready" if order == indices else "conflict", expected)
        assert len(file["hunks"]) == len(order)
        for i, hunk in enumerate(file["hunks"]):
            inverted = any((i - j) * (order.index(i) - order.index(j)) < 0 for j in indices)
            normal = "already_applied" if i % 2 else "relocated"
            assert hunk["status"] == ("overlap" if inverted else normal), (order, i)


def test_reproducible_independent_drift_preserves_target_only_text():
    rng = Random(3761)
    for _ in range(30):
        gap = "".join(f"目标独有 {i}\n" for i in range(rng.randrange(15)))
        top = "preface\n" * rng.randrange(4)
        bottom = "trailer\n" * rng.randrange(4)
        first = rng.choice([_LEFT, _LEFT_NEW])
        second = rng.choice([_RIGHT, _RIGHT_NEW])
        actual = top + first + gap + second + bottom
        expected = top + _LEFT_NEW + gap + _RIGHT_NEW + bottom
        single(
            _BASE, _AFTER, actual, "already_applied" if actual == expected else "ready", expected
        )
