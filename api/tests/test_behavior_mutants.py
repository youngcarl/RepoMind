"""Local-only controls; no model, repository fixtures, or execution of target code."""

from __future__ import annotations

import copy
import os
import shutil
import subprocess

import pytest
from repomind import behavior_mutants, grounded, sandbox
from repomind.behavior_mutants import KINDS, mutate


def _edit(before, after, path="mod.py"):
    return {"path": path, "before": before, "after": after}


@pytest.mark.parametrize(
    ("line", "result", "kind"),
    [
        ("return key >= 4", "return key > 4", "comparison"),
        ("return key not in cache", "return key in cache", "comparison"),
        ("return key is None", "return key is not None", "comparison"),
        ("return key and valid", "return key or valid", "boolean"),
        ("return key - 1", "return key + 1", "arithmetic"),
        ("return False", "return True", "return"),
        ("return 0", "return 1", "return"),
        ("return key.strip()", "return None", "return"),
        ("if key: return 1", "if not (key): return 1", "condition"),
        ("return 键 < 2", "return 键 <= 2", "comparison"),
    ],
)
def test_one_logic_site_only(line, result, kind):
    src = f"async def fetch(key, 键=1):\n    {line}  # unchanged >= 4\n"
    files = {"mod.py": src}
    expected, patch = sandbox.validate_edits(files, [_edit(line, result)])
    assert kind in KINDS
    assert mutate(files, files, "fetch") == (kind, patch)
    assert expected != files
    assert files["mod.py"] == src


def test_prioritize_named_method_and_break_ties_deterministically():
    files = {
        "zzz.py": "def other(a): return a >= 3\nclass C:\n    def normalize_key(self, x): return x + 1\n",
        "aaa.py": "def unrelated(normalize_key): return normalize_key == 4\n",
    }
    rev = dict(reversed(files.items()))
    choice = mutate(files, rev, "Normalize_key() fails for x")
    assert choice == mutate(rev, files, "Normalize_key() fails for x")
    kind, diff = choice
    assert kind == "arithmetic"
    assert "+    def normalize_key(self, x): return x - 1" in diff
    assert sandbox.changed_paths(diff) == ["zzz.py"]


def test_visible_fragments_never_select_a_hidden_branch_or_a_comment():
    first = "def color(flag):\n    # compare < here\n"
    hidden = "    if flag < 3:\n        return True\n"
    last = "    return flag + 5"
    files = {"mod.py": first + hidden + last}
    assert mutate(files, {"mod.py": first}, "color") is None
    for text in [last.strip(), first + grounded.GAP + last]:
        kind, diff = mutate(files, {"mod.py": text}, "color")
        assert kind == "arithmetic"
        assert "+    return flag - 5" in diff
        assert r"\ No newline at end of file" in diff
    for text in [
        last + grounded.GAP + first,
        "flag + 0",
        first + grounded.GAP + "3:",
        "+",
        "return flag +",
    ]:
        assert mutate(files, {"mod.py": text}, "color") is None


def test_ambiguous_fragment_rejected_but_distinct_context_supported():
    line = "    return x < 1\n"
    files = {"mod.py": "def alpha(x):\n" + line + "def beta(x):\n" + line}
    assert mutate(files, {"mod.py": line}, "beta") is None
    _, diff = mutate(files, files, "beta")
    assert diff.index(" def beta(x)") < diff.index("-    return x < 1")


@pytest.mark.parametrize(
    "path",
    [
        "tests/main.py",
        "test_lib.py",
        "lib_test.py",
        "conftest.py",
        "test/__init__.py",
        "security.py",
        "auth/login.py",
        "module.pyi",
        "pkg/app.js",
        "../bad.py",
    ],
)
def test_excludes_non_implementation_paths(path):
    files = {path: "def clamp(x): return x < 2\n"}
    assert mutate(files, files, "clamp") is None


@pytest.mark.parametrize(
    "source",
    [
        "import my_lib\n# return x > 1\nflag = x < 2\n",
        "def f(x=1+2): pass\n",
        "class C:\n    x = 1 + 2\n",
        "def test_alpha(x): return x + 1\n",
        "class TestHelpers:\n    def helper(self, x): return x + 1\n",
        "def f(x):\n    while x > 0: x -= 1\n    return x + 1\n",
        "def f(x):\n    for k in range(x + 1): pass\n",
        "def f(x): return f(x - 1) if x > 0 else 0\n",
        "def f(x):\n    global done\n    done = x > 0\n",
        "def check_permission(x): return x == 1\n",
        "def f(x): return open(x)\n",
        "def f(x):\n    assert x + 1\n",
        "def f(x):\n    msg = 'x + 1'\n",
        "def f(x):\n    return (\n        x\n    )\n",
        "def broken(:\n",
        "def f(x):\r    return x + 1\r",
        "class Custom(unittest.TestCase):\n    def helper(self, x): return x + 1\n",
        "def f(x): return x + 1\n" + "#" * sandbox.MAX_FILE_BYTES,
    ],
)
def test_abstain_on_unsupported_or_risky_sites(source):
    files = {"mod.py": source}
    assert mutate(files, files, "x") is None


def test_primary_mutates_only_new_lines_and_keeps_other_edits(tmp_path):
    head = "def cool(x):\n    return x < 2\n"
    middle = "\n# hidden\n\n"
    tail = "def warm(x):\n    return x\n"
    files = {"mod.py": head + middle + tail, "other.py": "flag = 1\n"}
    sources = {"mod.py": head + grounded.GAP + tail, "other.py": "flag = 1"}
    edits = [
        _edit("    return x\n", "    y = x\n    return y + 2\n"),
        _edit("flag = 1", "flag = 2", "other.py"),
        _edit("def cool(x):", "def cool(x):  # 备注\n    # shift"),
    ]
    original = copy.deepcopy((files, sources, edits))
    kind, diff = mutate(files, sources, "cool", edits=edits)
    assert kind == "arithmetic"
    assert (files, sources, edits) == original
    primary, plain = sandbox.validate_edits(files, edits)
    expected = {**primary, "mod.py": primary["mod.py"].replace("y + 2", "y - 2")}
    assert diff == sandbox._patch(files, expected)[1] != plain
    if not shutil.which("git"):
        pytest.skip("git not installed")
    for path, text in files.items():
        (tmp_path / path).write_bytes(text.encode())
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "-"],
        input=diff.encode(),
        cwd=tmp_path,
        check=True,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)},
    )
    assert {p: (tmp_path / p).read_bytes().decode() for p in files} == expected


def test_never_return_baseline_or_primary_when_first_choice_reverts_fix():
    files = {"mod.py": "def f(x): return x > 1\n"}
    edits = [_edit("x > 1", "x >= 1")]
    primary, diff = sandbox.validate_edits(files, edits)
    _, result = mutate(files, files, "f", edits=edits)
    assert result and result != diff
    assert "+def f(x): return not (x >= 1)" in result
    assert primary != files


def test_no_unseen_edits_or_effectless_context_mutants():
    files = {"mod.py": "def f(x):\n    # comment\n    return x < 1\n"}
    edits = [_edit("x < 1", "x < 2")]
    assert mutate(files, {"mod.py": "def f(x):"}, "f", edits=edits) is None
    assert mutate(files, files, "f", edits=[_edit("# comment", "# new")]) is None
    assert mutate(files, files, "f", edits=[_edit("x < 1", "open(x)")]) is None
    assert mutate(files, files, "f", edits=[_edit("x < 1", "x +")]) is None
    assert mutate(files, files, "f", edits=[_edit("x", "y")]) is None
    assert mutate(files, files, "f", edits=[]) is None
    assert mutate(files, files, "f", edits=[{}]) is None


def test_oversized_inputs_and_bad_windows_do_not_execute_code(monkeypatch, tmp_path):
    marker = tmp_path / "sentinel"
    code = f"open({str(marker)!r}, 'w')\ndef f(x): return x + 1\n"
    files = {"mod.py": code}
    monkeypatch.setattr(sandbox, "_docker_test", lambda *_: pytest.fail("no execution"))
    assert mutate(files, files, "f")
    assert not marker.exists()
    assert mutate(files, {"mod.py": None}, "f") is None
    assert mutate(files, {"else.py": code}, "f") is None
    assert mutate(files, {"mod.py": grounded.GAP.join(["x"] * 4)}, "f") is None
    assert mutate(files, {f"{x}.py": code for x in range(50)}, "f") is None


def test_bounds_attempts_and_enforces_static_gate(monkeypatch):
    calls = []

    def rejected(*args):
        calls.append(args)
        return [{"status": "failed"}]

    monkeypatch.setattr(sandbox, "verify", rejected)
    files = {"mod.py": "".join(f"def f{i}(x): return x + 1\n" for i in range(100))}
    assert mutate(files, files, "f90") is None
    assert len(calls) == behavior_mutants._MAX_TRIALS


def test_never_accept_malformed_window_on_a_second_primary_path():
    files = {"a.py": "p = 2\n", "b.py": "def jump(x): return x - 1\n"}
    sources = {**files, "a.py": "p = 2" + grounded.GAP + "invented"}
    edits = [_edit("p = 2", "p = 3", "a.py"), _edit("x - 1", "x - 2", "b.py")]
    assert mutate(files, sources, "jump", edits=edits) is None


def test_reject_primary_test_changes_even_alongside_valid_implementation_edit():
    files = {"tests/test_m.py": "assert jump(1) == 0\n", "m.py": "def jump(x): return x - 1\n"}
    edits = [_edit("0", "1", "tests/test_m.py"), _edit("x - 1", "x - 2", "m.py")]
    assert mutate(files, files, "jump", edits=edits) is None
