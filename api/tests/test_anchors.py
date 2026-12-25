"""Count-delimited review comments must never attach to a header or context line."""

from random import Random

import pytest
from repomind.anchors import changed_lines
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.sandbox import MAX_PATCH_BYTES, _patch, validate_edits

HEAD = "--- a/main.py\n+++ b/main.py\n"
CHANGE = "@@ -1 +1 @@\n-old\n+new\n"
EOF = "\\ No newline at end of file\n"


def test_sample_emitter_has_expected_reviewable_lines():
    _, patch = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    assert changed_lines(patch) == {
        *(("shop/pricing.py", "old", i) for i in (19, 20)),
        *(("shop/pricing.py", "new", i) for i in (6, 7, 8, 22, 23, 24, 25)),
        *(("tests/test_checkout.py", "new", i) for i in range(13, 26)),
    }


def test_zero_count_hunks_shift_each_side_and_reset_at_next_file():
    first = (
        "@@ -2,3 +2,4 @@\n before\n-old\n+new\n+extra\n after\n"
        "@@ -9,0 +11,2 @@\n+\n+text\n"
        "@@ -15,2 +17,0 @@\n-a\n-b\n"
        "@@ -23 +24 @@\n-x\n" + EOF + "+y\n" + EOF
    )
    second = "--- a/深层/示例 文本.md\t\n+++ b/深层/示例 文本.md\t\n@@ -0,0 +1 @@\n+新建内容\n"
    assert changed_lines(HEAD + first + second) == {
        *(("main.py", "old", i) for i in (3, 15, 16, 23)),
        *(("main.py", "new", i) for i in (3, 4, 11, 12, 24)),
        ("深层/示例 文本.md", "new", 1),
    }


def test_header_like_body_lines_cannot_redirect_or_invent_a_file():
    patch = (
        HEAD + "@@ -1,5 +1,5 @@\n"
        " context\n--- a/../ghost.py\n+++ b/../ghost.py\n"
        " @@ -90 +90 @@\n"
        " \\ No newline at end of file\n"
        "-@@ -99 +99 @@\n+@@ -1 +1 @@\n"
        "--- a/actual.py\n+++ b/actual.py\n"
        "@@ -1 +0,0 @@\n-removed\n"
    )
    assert changed_lines(patch) == {
        ("main.py", "old", 2),
        ("main.py", "new", 2),
        ("main.py", "old", 5),
        ("main.py", "new", 5),
        ("actual.py", "old", 1),
    }


@pytest.mark.parametrize(
    ("old", "new", "deleted", "added"),
    [
        ("", "first", (), (1,)),
        ("first\n", "", (1,), ()),
        ("line\nlast", "line\nlast\n", (2,), (2,)),
        ("a\nb\n", "a\nb", (2,), (2,)),
        ("x\ny", "z\ny", (1,), (1,)),
        ("old", "new", (1,), (1,)),
        ("-- a/fake.py", "++ b/fake.py", (1,), (1,)),
        ("keep\n", "\nkeep\n\n", (), (1, 3)),
        ("a\n\nb\n", "a\nb\n", (2,), ()),
        ("a\nb\n", "a\nb\nmore", (), (3,)),
        ("a\n\t\n", "a\n  \n", (2,), (2,)),
    ],
)
def test_real_emitter_handles_unterminated_lines_and_blank_changes(old, new, deleted, added):
    path = "中文 目录/main.py"
    _, patch = _patch({path: old}, {path: new})
    assert changed_lines(patch) == {
        *((path, "old", i) for i in deleted),
        *((path, "new", i) for i in added),
    }


def test_maximum_line_number_and_omitted_range_counts():
    patch = HEAD + "@@ -8000 +8000,1 @@\n-removed\n+added\n"
    assert changed_lines(patch) == {("main.py", "old", 8000), ("main.py", "new", 8000)}


def test_independent_line_origin_oracle_over_generated_edits():
    # Unique lines make provenance unambiguous; do not derive expected rows by
    # parsing a diff or using the emitter's matching algorithm.
    rng = Random(8302)
    for n in range(1, 66):
        source = [f"row-{i}\n" for i in range(n)]
        target = []
        expected = set()
        for i, line in enumerate(source, 1):
            action = (
                rng.choice(["keep", "keep", "add", "replace", "delete"]) if i > 1 else "replace"
            )
            if action in {"add", "replace"}:
                target.append(f"fresh-{i}\n")
                expected.add(("notes.md", "new", len(target)))
            if action in {"replace", "delete"}:
                expected.add(("notes.md", "old", i))
            else:
                target.append(line)
        _, patch = _patch({"notes.md": "".join(source)}, {"notes.md": "".join(target)})
        assert changed_lines(patch) == expected


@pytest.mark.parametrize(
    "patch",
    [
        None,
        b"patch",
        "",
        "\n",
        HEAD,
        CHANGE,
        HEAD + CHANGE[:-1],
        "diff --git a/main.py b/main.py\n" + HEAD + CHANGE,
        HEAD.replace("main.py", "../unsafe.py") + CHANGE,
        HEAD.replace("main.py", "path with space.py") + CHANGE,
        HEAD.replace("+++ b/main.py", "+++ b/renamed.py") + CHANGE,
        HEAD.replace("+++ b/main.py", "+++ /dev/null") + CHANGE,
        HEAD + CHANGE + HEAD + CHANGE,
        HEAD + CHANGE + HEAD.replace("main.py", "MAIN.PY") + CHANGE,
        HEAD + CHANGE + HEAD.replace("main.py", "main.py/nested.py") + CHANGE,
        HEAD + CHANGE + HEAD.replace("main.py", "next.py"),
        "".join(HEAD.replace("main", f"module{i}") + CHANGE for i in range(5)),
        HEAD + CHANGE.replace("old", "bad\x00source"),
        HEAD + CHANGE.replace("new", "bad\udcff"),
        HEAD + CHANGE.replace("new", "文" * (MAX_PATCH_BYTES // 3 + 1)),
        HEAD + CHANGE + "trailing body\n",
        HEAD + CHANGE + "+orphan\n",
        HEAD + CHANGE.replace("\n", "\r\n"),
        HEAD + "@@ -1 +1 @@\n same\n",
        HEAD + "@@ -1 +1 @@\n-same\n+same\n",
        HEAD + "@@ -0,0 +0,0 @@\n",
        HEAD + "@@ -0 +0 @@\n-before\n+after\n",
        HEAD + "@@ -1 +2 @@\n-old\n+new\n",
        HEAD + "@@ -8000,2 +8000 @@\n-one\n-two\n+merged\n",
        HEAD + "@@ -" + "9" * 5000 + " +1 @@\n-old\n+new\n",
        HEAD + "@@ -1 +1 @@\n-old\n-extra\n+new\n",
        HEAD + "@@ -1 +1 @@\n-old\n",
        HEAD + "@@ -1 +1 @@\n?old\n+new\n",
        HEAD + CHANGE + CHANGE,
        HEAD + CHANGE + "@@ -8 +9 @@\n-x\n+y\n",
        HEAD + "@@ -1,2 +1,2 @@\n-old\n+new\n" + HEAD.replace("main", "fake") + CHANGE,
        HEAD + CHANGE + EOF * 2,
        HEAD + CHANGE + EOF + "@@ -7 +7 @@\n-x\n+y\n",
        HEAD + "@@ -1 +1 @@\n" + EOF + "-old\n+new\n",
        HEAD + "@@ -1 +1,2 @@\n-old\n+new\n" + EOF + "+tail\n",
        HEAD + "@@ -1 +1 @@\n-\n" + EOF + "+new\n",
    ],
)
def test_invalid_or_ambiguous_patch_yields_no_partial_anchor_set(patch):
    with pytest.raises(ValueError):
        changed_lines(patch)
