"""A patch path list must come only from validated, count-delimited file headers."""

import pytest
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.sandbox import MAX_PATCH_BYTES, _patch, changed_paths, validate_edits

EOF = "\\ No newline at end of file\n"
HEAD = "--- a/main.py\n+++ b/main.py\n"
CHANGE = "@@ -1 +1 @@\n-old\n+new\n"


def test_actual_emitter_sample_and_distinct_file_order():
    _, patch = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    assert changed_paths(patch) == ["shop/pricing.py", "tests/test_checkout.py"]
    files = {"中文 路径/逻辑.py": "a\n", "src/notes.md": "b"}
    paths, patch = _patch(files, {path: text + "x" for path, text in files.items()})
    assert changed_paths(patch) == paths
    assert changed_paths(HEAD.replace("main", "z") + CHANGE + HEAD + CHANGE) == ["z.py", "main.py"]


def test_header_lookalikes_are_hunk_content():
    # Removed '-- a/...', inserted '++ b/...', unchanged '@@ ...' and literal EOF text.
    body = "@@ -1,4 +1,4 @@\n--- a/../fake.py\n+++ b/../fake.py\n @@ -1 +1 @@\n  \t\n " + EOF
    patch = HEAD + body + HEAD.replace("main", "next") + CHANGE
    assert changed_paths(patch) == ["main.py", "next.py"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("", "first"),
        ("first\n", ""),
        ("a\nb", "a\nb\n"),
        ("a\nb\n", "a\nb"),
        ("a\nb", "x\nb"),
        ("old", "new"),
        ("old\n", "\n"),
        ("a\n", "\na\n\n"),
        ("-- a/fake.py", "++ b/fake.py"),
        ("old\n" + "keep\n" * 20 + "last", "new\nline\n" + "keep\n" * 20 + "changed"),
    ],
)
def test_emitted_edge_cases(old, new):
    paths, patch = _patch({"main.py": old}, {"main.py": new})
    assert changed_paths(patch) == paths


@pytest.mark.parametrize(
    "body",
    [
        "@@ -0,0 +1 @@\n+foo\n" + EOF,
        "@@ -1 +0,0 @@\n-foo\n" + EOF,
        "@@ -4,0 +5,2 @@\n+\n+line\n@@ -9 +10,0 @@\n-removed\n",
        "@@ -1,1 +1,1 @@\n-same\n" + EOF + "+same\n",
        "@@ -8000 +8000 @@\n-old\n+new\n",
    ],
)
def test_counts_insertions_deletions_and_omitted_terminal_lf(body):
    assert changed_paths(HEAD + body) == ["main.py"]


@pytest.mark.parametrize(
    "patch",
    [
        None,
        b"not text",
        "",
        "\n",
        HEAD,
        CHANGE,
        "diff --git a/main.py b/main.py\n" + HEAD + CHANGE,
        HEAD.replace("+++ b/main.py", "+++ b/other.py") + CHANGE,
        HEAD.replace("+++ b/main.py", "+++ /dev/null") + CHANGE,
        HEAD.replace("main.py", "../unsafe.py") + CHANGE,
        HEAD.replace("main.py", ".git/hooks/test") + CHANGE,
        HEAD.replace("main.py", "dir\\bad.py") + CHANGE,
        HEAD.replace("main.py", "main.py\tdate") + CHANGE,
        HEAD.replace("main.py", "path with spaces.py") + CHANGE,
        (HEAD + CHANGE) * 2,
        HEAD + CHANGE + HEAD.replace("main", "MAIN") + CHANGE,
        HEAD + CHANGE + HEAD.replace("main.py", "main.py/other.py") + CHANGE,
        "".join(HEAD.replace("main", str(i)) + CHANGE for i in range(5)),
        HEAD + CHANGE[:-1],
        HEAD + CHANGE + "\n",
        HEAD + CHANGE + "unparsed text\n",
        HEAD + CHANGE + HEAD,
        HEAD + CHANGE.replace("\n", "\r\n"),
        HEAD + CHANGE.replace("new", "new\x00"),
        HEAD + CHANGE.replace("old", "\u202econtrol"),
        HEAD + CHANGE.replace("old", "\udcff"),
        HEAD + CHANGE.replace("new", "测" * (MAX_PATCH_BYTES // 3 + 1)),
    ],
)
def test_reject_invalid_envelopes_and_paths(patch):
    with pytest.raises(ValueError):
        changed_paths(patch)


@pytest.mark.parametrize(
    "body",
    [
        "@@ -1 +1 @@\n",
        "@@ -1 +1 @@\n-old\n",
        "@@ -1 +1 @@\n same\n",
        "@@ -1 +1 @@\n-same\n+same\n",
        "@@ -0,0 +0,0 @@\n",
        "@@ -0 +0 @@\n-x\n+y\n",
        "@@ -1 +2 @@\n-x\n+y\n",
        "@@ -2,0 +2 @@\n+y\n",
        "@@ -8000,2 +8000 @@\n-x\n-y\n+z\n",
        "@@ -" + "9" * 5000 + " +1 @@\n-x\n+y\n",
        "@@ -1 +1 @@\n-old\n-extra\n+new\n",
        "@@ -1 +1 @@\n-old\n?new\n",
        CHANGE + CHANGE,
        CHANGE + "@@ -10 +11 @@\n-x\n+y\n",
        CHANGE + "+extra\n",
        CHANGE + " \\ No newline at end of file\n",
        CHANGE + EOF * 2,
        CHANGE + EOF + "@@ -9 +9 @@\n-x\n+y\n",
        "@@ -1 +1 @@\n" + EOF + "-x\n+y\n",
        "@@ -1 +1 @@\n-\n" + EOF + "+y\n",
        "@@ -1,2 +1 @@\n-x\n" + EOF + "-y\n+z\n",
        "@@ -1 +1,2 @@\n-x\n+y\n" + EOF + "+z\n",
        "@@ -1 +1,2 @@\n same\n" + EOF + "+z\n",
        # The declared second old/new lines consume these fake headers. The subsequent
        # hunk cannot reset its ranges as though a new file had actually begun.
        "@@ -1,2 +1,2 @@\n-old\n+new\n" + HEAD.replace("main", "fake") + CHANGE,
    ],
)
def test_reject_malformed_hunks(body):
    with pytest.raises(ValueError):
        changed_paths(HEAD + body)
