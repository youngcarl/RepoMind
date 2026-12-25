"""Text-only patch application: no importing or running repository source."""

from random import Random

import pytest
from repomind import indexer, sandbox
from repomind.materialize import apply_patch
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES

HEAD = "--- a/main.py\n+++ b/main.py\n"
CHANGE = "@@ -1 +1 @@\n-old\n+new\n"
PATCH = HEAD + CHANGE
EOF = "\\ No newline at end of file\n"


def test_sample_exact_edits_and_detached_result():
    original = SAMPLE_FILES.copy()
    expected, patch = sandbox.validate_edits(original, SAMPLE_EDITS)
    updated = apply_patch(original, patch)
    assert updated == expected and updated is not original
    updated.clear()
    assert original == SAMPLE_FILES


def test_later_file_mismatch_cannot_mutate_first_file():
    files = {"a.py": "first\n", "b.py": "second\n"}
    target = {"a.py": "one\n", "b.py": "two\n"}
    _, patch = sandbox._patch(files, target)
    broken = patch.replace("-second\n", "-other\n")
    with pytest.raises(ValueError):
        apply_patch(files, broken)
    assert files == {"a.py": "first\n", "b.py": "second\n"}
    assert apply_patch(files, patch) == target


def test_unicode_spaces_fake_headers_shifted_hunks_and_eof_are_exact():
    name = "目录/价格 面板.py"
    gap = "".join(f"line {i}\n" for i in range(25))
    files = {name: "-- a/ghost.py\nfirst\n" + gap + "last", "other.py": "new\n"}
    target = {name: "++ b/ghost.py\nfirst\ninserted\n" + gap + "end\n", "other.py": "updated"}
    _, patch = sandbox._patch(files, target)
    assert "--- a/ghost.py\n" in patch and "+++ b/ghost.py\n" in patch
    assert patch.count("\n@@ ") >= 3 and patch.count(EOF) == 2
    assert apply_patch(files, patch) == target


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("", "new"),
        ("x\n", ""),
        ("x", ""),
        ("", "x\n"),
        ("x\n", "x"),
        ("x", "x\n"),
        ("a\ntail", "b\ntail"),
        ("\n", "a\n\n"),
        ("a\n\n", "\n"),
        ("\t\n", "  \n"),
        ("-- a/not.py", "++ b/not.py"),
        ("café\n", "cafe\u0301\n"),
    ],
)
def test_empty_file_and_byte_exact_line_endings(old, new):
    files = {"README.md": "keep\n", "main.py": old}
    target = {**files, "main.py": new}
    _, patch = sandbox._patch(files, target)
    assert apply_patch(files, patch) == target


def test_generated_patch_roundtrip_over_arbitrary_literal_text():
    rng = Random(98713)
    values = [
        "",
        " ",
        "\t",
        "字",
        "one",
        "two",
        "@@ -1 +1 @@",
        "-- a/ghost.py",
        "++ b/ghost.py",
        "\\ No newline at end of file",
    ]

    def text():
        return "\n".join(rng.choices(values, k=rng.randrange(1, 34))) + rng.choice(["", "\n"])

    for i in range(80):
        original = {"README.md": "retained\n"}
        target = original.copy()
        for j in range(i % 4 + 1):
            path = f"app/源 代码{j}.py"
            original[path] = text()
            target[path] = text()
            if target[path] == original[path]:
                target[path] += "x"
        _, patch = sandbox._patch(original, target)
        assert apply_patch(original, patch) == target


@pytest.mark.parametrize(
    ("base", "body"),
    [
        ("old\n", "@@ -1 +1 @@\n-other\n+new\n"),
        ("a\nold\n", "@@ -1,2 +1,2 @@\n A\n-old\n+new\n"),
        ("a \nold\n", "@@ -1,2 +1,2 @@\n a\n-old\n+new\n"),
        ("cafe\u0301\n", "@@ -1 +1 @@\n-café\n+new\n"),
        ("other\nold\n", CHANGE),
        ("old\n", "@@ -2 +2 @@\n-old\n+new\n"),
        ("old\n", "@@ -2,0 +3 @@\n+new\n"),
        ("old", CHANGE),
        ("old\n", "@@ -1 +1 @@\n-old\n" + EOF + "+new\n"),
        ("old\nnext\n", CHANGE + EOF),
        ("old", "@@ -1,0 +2 @@\n+new\n"),
        ("old\ntail", "@@ -1,2 +1,2 @@\n-old\n+new\n tail\n"),
    ],
)
def test_well_framed_but_wrong_origin_text_or_eof_is_not_fuzzily_matched(base, body):
    patch = HEAD + body
    assert sandbox.changed_paths(patch) == ["main.py"]
    with pytest.raises(ValueError):
        apply_patch({"main.py": base}, patch)


def test_same_result_in_noncanonical_form_rejected():
    # Extra ,1 range counts, reordered file sections, or omitted context are
    # parseable but never equal to the original emitter's canonical byte stream.
    files = {"main.py": "old\n", "second.py": "old\n"}
    second = PATCH.replace("main.py", "second.py")
    assert apply_patch(files, PATCH + second) == {"main.py": "new\n", "second.py": "new\n"}
    for patch in (HEAD + CHANGE.replace("-1 +1", "-1,1 +1,1"), second + PATCH):
        assert sandbox.changed_paths(patch)
        with pytest.raises(ValueError, match="规范"):
            apply_patch(files, patch)
    with pytest.raises(ValueError, match="规范"):
        apply_patch({"main.py": "old\ntrailing\n"}, PATCH)


@pytest.mark.parametrize(
    "patch",
    [
        None,
        b"bad",
        "",
        "\n",
        HEAD,
        PATCH[:-1],
        PATCH * 2,
        HEAD + CHANGE * 2,
        PATCH.replace("main.py", "absent.py"),
        PATCH.replace("main.py", "../main.py"),
        PATCH.replace("main.py", "MAIN.py"),
        PATCH.replace("main.py", "main.py/dir.py"),
        PATCH.replace("+++ b/main.py", "+++ /dev/null"),
        PATCH.replace("+1 @@", "+2 @@"),
        PATCH.replace("+1 @@", "+1,2 @@"),
        PATCH.replace("+new", "+old"),
        PATCH + EOF * 2,
        PATCH.replace("+new", "+new\x00"),
        PATCH.replace("+new", "+bad\udfff"),
        PATCH.replace("+new", "+API_KEY = 'example-value'"),
        PATCH.replace("+new", "+" + "x" * 2049),
        PATCH.replace("+new", "+" + "x" * sandbox.MAX_PATCH_BYTES),
    ],
)
def test_malformed_missing_unsafe_or_unchanged_changes_rejected(patch):
    with pytest.raises(ValueError):
        apply_patch({"main.py": "old\n"}, patch)


@pytest.mark.parametrize(
    "files",
    [
        None,
        [],
        {},
        {"main.py": None},
        {"main.py": b"old\n"},
        {1: "old\n"},
        {"main.py": "old\r\n"},
        {"main.py": "old\n", "other.py": "\ufeffx"},
        {"main.py": "old\n", "other.py": "\x00"},
        {"main.py": "old\n", "other.py": "\udcff"},
        {"main.py": "old\n", "other.py": "PASSWORD = 'synthetic'"},
        {"main.py": "old\n", "hidden.bin": "x"},
        {"main.py": "old\n", ".env": "x"},
        {"main.py": "old\n", "../file.py": "x"},
        {"main.py": "old\n", "MAIN.py": "x"},
        {"main.py": "old\n", "Main.py/nested.py": "x"},
        {"main.py": "old\n", "other.py": "x" * 2049},
        {"main.py": "old\n", "other.py": ("字" * 1023 + "\n") * 44},
        {"main.py": "old\n", **{f"p{i}.py": "" for i in range(300)}},
    ],
)
def test_base_and_untouched_entries_must_be_valid(files):
    with pytest.raises(ValueError):
        apply_patch(files, PATCH)


def test_wholly_blank_snapshot_is_not_publishable():
    for old, new in (("", "x"), ("old\n", " \n")):
        files = {"main.py": old}
        _, patch = sandbox._patch(files, {"main.py": new})
        with pytest.raises(ValueError, match="非空白"):
            apply_patch(files, patch)


def test_total_source_bytes_count_utf8_not_characters():
    block = ("x" * 1023 + "\n") * 128
    files = {f"bulk{i}.md": block for i in range(15)}
    files.update({"last.md": block[:-4], "main.py": "old\n"})
    assert sum(len(s.encode()) for s in files.values()) == indexer.MAX_SOURCE_BYTES
    assert apply_patch(files, PATCH)["main.py"] == "new\n"
    with pytest.raises(ValueError):
        apply_patch(files, PATCH.replace("+new", "+中文"))


def test_total_and_per_changed_file_line_budgets():
    files = {"main.py": "old\n", "one.md": "\n" * 40000, "two.md": "\n" * 39999}
    growing = HEAD + "@@ -1 +1,2 @@\n-old\n+one\n+two\n"
    assert apply_patch(files, PATCH)["main.py"] == "new\n"
    with pytest.raises(ValueError):
        apply_patch(files, growing)
    with pytest.raises(ValueError):
        apply_patch({"main.py": "old\n" + "\n" * 8000}, PATCH)
    context = HEAD + "@@ -1,4 +1,5 @@\n-old\n+one\n+two\n \n \n \n"
    with pytest.raises(ValueError):
        apply_patch({"main.py": "old\n" + "\n" * 7999}, context)
