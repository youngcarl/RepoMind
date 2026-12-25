"""Snapshot comparison oracles, with Git as an independent consumer of the display diffs."""

import shutil
import subprocess
from copy import deepcopy
from types import SimpleNamespace

import pytest
from repomind.comparison import MAX_DIFF_LINES, compare, file_diff
from repomind.indexer import build_index


def snapshot(files, label="base"):
    return SimpleNamespace(
        id=label,
        name=f"demo-{label}",
        revision=f"rev-{label}",
        files=files,
        graph=build_index(files),
    )


def pair(path, old, new):
    # Rendering a single file must not rebuild a graph or enumerate impact paths.
    return tuple(
        SimpleNamespace(files={path: body} if body is not None else {}) for body in (old, new)
    )


def test_comparison_order_counts_and_both_import_graphs():
    common = {
        "service.py": "import former, current\n",
        "tests/test_core.py": "import service\n",
        "notes.md": "Stable",
    }
    old = {
        **common,
        "former.py": "amount = 20\n",
        "z.py": "a\n\n",
        "a.py": "",
        "t.py": "gone",
        "tests/test_old.py": "import former\n",
    }
    new = {
        **common,
        "current.py": old["former.py"],
        "a.py": "\n",
        "z.py": "beta",
        "b.py": "new",
        "tests/test_new.py": "import current\n",
    }
    base, head = snapshot(old), snapshot(new, "head")
    frozen = deepcopy((base, head))
    report = compare(base, head)
    assert (base, head) == frozen
    assert report["base"] == {"id": "base", "name": "demo-base", "revision": "rev-base"}
    assert report["head"] == {"id": "head", "name": "demo-head", "revision": "rev-head"}
    assert report["counts"] == dict(added=2, deleted=2, modified=2, renamed=1, unchanged=3)
    assert report["changes"] == [
        dict(kind="modified", path="a.py", old_path=None, old_lines=0, new_lines=1),
        dict(kind="modified", path="z.py", old_path=None, old_lines=2, new_lines=1),
        dict(kind="added", path="b.py", old_path=None, old_lines=0, new_lines=1),
        dict(kind="added", path="tests/test_new.py", old_path=None, old_lines=0, new_lines=1),
        dict(kind="deleted", path="t.py", old_path=None, old_lines=1, new_lines=0),
        dict(kind="deleted", path="tests/test_old.py", old_path=None, old_lines=1, new_lines=0),
        dict(kind="renamed", path="current.py", old_path="former.py", old_lines=1, new_lines=1),
    ]
    assert report["before"]["roots"] == sorted(old.keys() - common.keys())
    assert report["after"]["roots"] == sorted(new.keys() - common.keys())
    assert report["before"]["affected"][-1]["chain"] == [
        "tests/test_core.py",
        "service.py",
        "former.py",
    ]
    assert report["after"]["affected"][-1]["chain"] == [
        "tests/test_core.py",
        "service.py",
        "current.py",
    ]
    assert report["tests"] == ["tests/test_core.py", "tests/test_new.py", "tests/test_old.py"]
    base.files, head.files = dict(reversed(old.items())), dict(reversed(new.items()))
    assert compare(base, head) == report
    inverse = compare(head, base)
    assert inverse["before"] == report["after"]
    assert inverse["after"] == report["before"]
    assert inverse["tests"] == report["tests"]


def test_identical_snapshot_is_a_noop_without_impact_calls(monkeypatch):
    def forbid(*_):
        pytest.fail("no changes must not call impact.analyze")

    monkeypatch.setattr("repomind.comparison.impact.analyze", forbid)
    repo = snapshot({"x.py": "", "docs.md": "# sample"})
    report = compare(repo, repo)
    assert report["before"] is report["after"] is None
    assert report["counts"] == dict(added=0, deleted=0, modified=0, renamed=0, unchanged=2)
    assert report["tests"] == report["changes"] == []
    for path in ("x.py", "docs.md", "oops.py"):
        with pytest.raises(KeyError):
            file_diff(repo, repo, path)


def test_single_sided_impact_and_unsupported_language():
    base, head = snapshot({}), snapshot({"api.java": "class Api {}"}, "head")
    result = compare(base, head)
    assert result["before"] is None
    assert result["after"]["unsupported"] == ["api.java"]
    reverse = compare(head, base)
    assert reverse["before"] == result["after"]
    assert reverse["after"] is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"a.py": "same", "b.py": "same"}, {"c.py": "same"}),
        ({"a.py": ""}, {"c.py": "", "d.py": ""}),
        ({"a.py": "same", "keep.py": "same"}, {"c.py": "same", "keep.py": "same"}),
        ({"a.py": "same"}, {"b.py": "same\n"}),
        ({"a.py": "same", "b.py": "x"}, {"b.py": "same"}),
    ],
)
def test_ambiguous_or_nonidentical_content_never_implies_rename(old, new):
    base, head = snapshot(old), snapshot(new)
    report = compare(base, head)
    assert report["counts"]["renamed"] == 0
    for change in report["changes"]:
        assert change["old_path"] is None
        assert file_diff(base, head, change["path"])["diff"]


def test_exact_renames_only_resolve_under_new_path():
    base = snapshot({"old.py": "first\nsecond", "z.py": ""})
    head = snapshot({"new.py": "first\nsecond", "b.py": ""})
    result = compare(base, head)
    assert result["counts"]["renamed"] == 2
    assert [c["path"] for c in result["changes"]] == ["b.py", "new.py"]
    for path in head.files:
        assert file_diff(base, head, path) == {"diff": "", "omitted": False, "reason": None}
    for path in base.files:
        with pytest.raises(KeyError):
            file_diff(base, head, path)


def test_git_headers_and_end_of_file_markers():
    path = "支付 rules.py"
    added = file_diff(*pair(path, None, "a"), path)
    assert added == dict(
        diff="--- /dev/null\n+++ b/支付 rules.py\t\n@@ -0,0 +1 @@\n+a\n\\ No newline at end of file\n",
        omitted=False,
        reason=None,
    )
    deleted = file_diff(*pair(path, "a\n", None), path)
    assert deleted["diff"] == "--- a/支付 rules.py\t\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
    change = file_diff(*pair(path, "old", "new"), path)
    assert change["diff"].count("\\ No newline at end of file\n") == 2


@pytest.mark.skipif(shutil.which("git") is None, reason="Git CLI required for apply oracle")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (None, ""),
        ("", None),
        (None, "a\nb"),
        ("a\nb", None),
        ("", "one"),
        ("two", ""),
        ("abc", "abc\n"),
        ("x\n", "x"),
        ("x\ntail", "y\ntail"),
        ("foo", "bar"),
        ("1\n" * 7200 + "old\n" + "2\n" * 400, "1\n" * 7200 + "new\n" + "2\n" * 400),
        ("foo\n" * 70, "foo\n" * 75),
        (
            "prefix\n" * 10 + "a\n" + "mid\n" * 11 + "b\n",
            "prefix\n" * 10 + "z\n" + "mid\n" * 11 + "q\n",
        ),
    ],
    ids=[
        "empty-add",
        "empty-delete",
        "add",
        "delete",
        "populate",
        "clear",
        "add-lf",
        "drop-lf",
        "context-eof",
        "replace-eof",
        "large-repeated-local",
        "append-repeat",
        "shift-hunks",
    ],
)
def test_git_apply_roundtrip(tmp_path, old, new):
    path = "docs/说明 file.md"
    file = tmp_path / path
    if old is not None:
        file.parent.mkdir()
        file.write_bytes(old.encode())
    preview = file_diff(*pair(path, old, new), path)
    assert not preview["omitted"]
    args = ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"]
    completed = subprocess.run(
        args, input=preview["diff"].encode(), cwd=tmp_path, capture_output=True, timeout=5
    )
    assert completed.returncode == 0, completed.stderr
    if new is None:
        assert not file.exists()
    else:
        assert file.read_bytes() == new.encode()


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("", "字" * 44000, "128 KiB"),
        ("x\n" * 8001, "", "8,000"),
        ("A\n" + "x\n" * 7000 + "B\n", "C\n" + "x\n" * 7000 + "D\n", "预算"),
    ],
)
def test_input_limits_short_circuit_before_matching(monkeypatch, old, new, reason):
    def fail(*_, **__):
        pytest.fail("the quadratic matcher must not run")

    monkeypatch.setattr("repomind.comparison.difflib.unified_diff", fail)
    result = file_diff(*pair("x.py", old, new), "x.py")
    assert result["omitted"] and not result["diff"]
    assert reason in result["reason"]


@pytest.mark.parametrize("new", ["字" * 1000 + "\n", "x\n" * (MAX_DIFF_LINES - 4) + "tail"])
def test_output_oversize_is_not_served_as_a_partial_patch(new):
    if new.startswith("字"):
        new *= 22
    result = file_diff(*pair("x.py", None, new), "x.py")
    assert result["omitted"] and not result["diff"]
    assert "64 KiB" in result["reason"]


def test_exact_output_line_threshold_allowed():
    preview = file_diff(*pair("f.py", None, "x\n" * (MAX_DIFF_LINES - 3)), "f.py")
    assert not preview["omitted"]
    assert preview["diff"].count("\n") == MAX_DIFF_LINES


def test_unrepresentable_header_is_never_interpolated():
    path = "bad.py\n+++ b/other.py"
    preview = file_diff(*pair(path, None, "payload\n"), path)
    assert preview["omitted"] and not preview["diff"]
