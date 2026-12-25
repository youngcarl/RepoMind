"""Inspect the benchmark contract as text/AST. Never run a fixture on the host."""

import ast
import io
import re
import sys
import zipfile
from pathlib import PurePosixPath

import pytest
from repomind.impact import analyze
from repomind.indexer import build_index, ingest, is_sensitive, search
from repomind.sandbox import changed_paths, validate_edits, verify

from scripts.agentbench.cases import CASES, Case


def test_distinct_fixtures_and_safe_prompts():
    assert isinstance(CASES, tuple) and len(CASES) == 5
    assert len({case.slug for case in CASES}) == len(CASES)
    assert len({case.target for case in CASES}) == len(CASES)
    for case in CASES:
        assert re.fullmatch(r"[a-z][a-z0-9-]{1,19}", case.slug)
        assert re.search(r"[\u4e00-\u9fff]", case.title)
        assert 30 < len(case.prompt) <= 1500 and not is_sensitive(case.prompt)
        assert 4 <= len(case.files) <= 9
        assert "/" not in case.target and case.target.endswith(".py")
        assert all(PurePosixPath(p).stem not in sys.stdlib_module_names for p in case.files)


def _snapshot(case: Case) -> dict[str, str]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        for path, text in sorted(case.files.items()):
            zip_file.writestr("repo/" + path, text.encode("utf-8"))
    return ingest(buffer.getvalue())


def _module(source: str, allowed: set[str]) -> ast.Module:
    assert source.endswith("\n") and "\r" not in source and "\ufeff" not in source
    tree = ast.parse(source)
    # No top-level use of the host environment, loader or unittest.main().
    for node in tree.body:
        if isinstance(node, ast.Expr):
            assert isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        else:
            assert isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert node in tree.body and {a.name for a in node.names} <= allowed
        elif isinstance(node, ast.ImportFrom):
            assert node in tree.body and node.level == 0 and node.module in allowed
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            assert not node.decorator_list
    return tree


def _test_methods(tree: ast.Module) -> set[str]:
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    assert len(classes) == 1
    cls = classes[0]
    assert [ast.unparse(base) for base in cls.bases] == ["unittest.TestCase"]
    for method in cls.body:
        assert isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
        assert ast.unparse(method.args) == "self"
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("assert")
            for node in ast.walk(method)
        )
    names = {method.name for method in cls.body}
    assert len(names) == len(cls.body)
    return names


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.slug)
def test_snapshot_graph_and_retrieval_are_grounded(case):
    files = _snapshot(case)
    assert files == case.files
    index = build_index(files)
    first = search(files, index, case.prompt)[0]
    assert first["path"] == case.target
    lines = files[case.target].splitlines()
    assert first["snippet"] == "\n".join(lines[first["start"] - 1 : first["end"]])
    affected = analyze(index, [case.target])
    assert affected["tests"] == [f"tests/test_{case.target}"]
    callers = {
        row["path"] for row in affected["affected"] if not row["is_test"] and row["distance"] == 1
    }
    assert callers
    # Ensure at least one actual distractor, not another dependency of the target.
    linked = {edge[k] for edge in index["edges"] for k in ("source", "target")}
    assert set(files) - linked


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.slug)
def test_hidden_oracle_is_not_part_of_the_snapshot(case):
    target_module = PurePosixPath(case.target).stem
    allowed = {PurePosixPath(p).stem for p in case.files} | {"unittest"}
    trees = {path: _module(source, allowed) for path, source in case.files.items()}
    visible = trees[f"tests/test_{case.target}"]
    assert len(_test_methods(visible)) == 3
    hidden = _module(case.hidden, {"unittest", target_module})
    names = _test_methods(hidden)
    assert len(names) == 4
    assert all(isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef)) for node in hidden.body)
    imports = [n for n in hidden.body if isinstance(n, ast.ImportFrom)]
    assert len(imports) == 1 and imports[0].module == target_module
    functions = {n.name for n in trees[case.target].body if isinstance(n, ast.FunctionDef)}
    assert functions and {a.name for a in imports[0].names} == functions
    for source in (*case.files.values(), case.prompt):
        assert case.hidden not in source
        assert all(name not in source for name in names)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.slug)
def test_reference_and_single_rule_negative_control_pass_static_gates(case):
    assert case.files[case.target].count(case.before) == 1
    assert case.before != case.files[case.target]
    gold_lines, miss_lines = case.after.splitlines(), case.near_miss.splitlines()
    assert sum(a != b for a, b in zip(gold_lines, miss_lines, strict=True)) == 1
    for edit in (case.after, case.near_miss):
        expected = case.files[case.target].replace(case.before, edit, 1)
        _module(expected, {"collections", "unicodedata"})
        updated, patch = validate_edits(
            case.files, [{"path": case.target, "before": case.before, "after": edit}]
        )
        assert changed_paths(patch) == [case.target]
        assert updated == {**case.files, case.target: expected}
        checks = verify(case.files, updated, run_tests=False)
        assert [check["status"] for check in checks] == ["passed"] * 3 + ["skipped"]
