"""Opt-in, container-only behavioral oracle for the bundled synthetic cases.

One case, one disposable container, six independent Python interpreters. There
is intentionally no entry point accepting repository paths, patches or code.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import uuid
from contextlib import suppress
from pathlib import PurePosixPath
from types import MappingProxyType

from repomind import sandbox

from .cases import CASES

_VARIANTS = ("baseline", "gold", "near_miss")
_SUITES = ("visible", "hidden")
_FIELDS = {"visible", "visible_failed", "hidden", "hidden_failed"}
_TEST_PATH = re.compile(r"tests/test_[a-zA-Z0-9_]+\.py")
# Freeze copies, not references to the mutable dictionaries used in other benchmarks.
_FIXTURES = MappingProxyType(
    {
        item.slug: (
            item.target,
            item.before,
            item.after,
            item.near_miss,
            item.hidden,
            tuple(item.files.items()),
        )
        for item in CASES
    }
)


def _expected_ids(tests: dict[str, str]) -> list[str]:
    """Static inventory for these plain TestCase methods. No imports or evaluation."""
    expected = []
    for path, text in tests.items():
        if not _TEST_PATH.fullmatch(path):
            raise ValueError("无效的内置测试文件名")
        module = PurePosixPath(path).stem
        tree = ast.parse(text)
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        declared = [
            n for n in ast.walk(tree) if isinstance(n, functions) and n.name.startswith("test")
        ]
        methods = [
            f"{module}.{cls.name}.{fn.name}"
            for cls in tree.body
            if isinstance(cls, ast.ClassDef)
            for fn in cls.body
            if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test")
        ]
        if len(methods) != len(declared):
            raise ValueError("仅支持顶层测试类的同步用例")
        if not methods:
            raise ValueError("测试文件未声明用例")
        expected.extend(methods)
    if not expected or len(expected) != len(set(expected)):
        raise ValueError("测试清单为空或包含重复用例")
    return sorted(expected)


def _fixture(slug: str) -> tuple[bytes, dict[str, int]]:
    if type(slug) is not str or slug not in _FIXTURES:
        raise RuntimeError("行为验收仅支持内置合成用例")
    try:
        target, before, gold, near_miss, hidden, entries = _FIXTURES[slug]
        files = dict(entries)
        if not all(sandbox._path_ok(path) for path in files) or "/" in target or gold == near_miss:
            raise ValueError
        tests = {
            "visible": {path: text for path, text in entries if path.startswith("tests/test_")},
            "hidden": {"tests/test_oracle_hidden.py": hidden},
        }
        expected = {side: _expected_ids(suite) for side, suite in tests.items()}
        variants = {"baseline": files[target]}
        for key, after in (("gold", gold), ("near_miss", near_miss)):
            updated, _ = sandbox.validate_edits(
                files, [{"path": target, "before": before, "after": after}]
            )
            variants[key] = updated[target]
        payload = {
            "target": target,
            "sources": {
                p: text for p, text in entries if not p.startswith("tests/") and p != target
            },
            "variants": variants,
            "suites": tests,
            "expected": expected,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return data, {side: len(ids) for side, ids in expected.items()}
    except (LookupError, TypeError, ValueError, SyntaxError, RecursionError, OverflowError):
        raise RuntimeError("内置合成用例的文件、替换或测试清单不完整") from None


# Only these fixed scripts execute, and only in the restricted container. Each child
# sees one variant + one suite, using a fresh temp directory and interpreter state.
_CHILD = r"""
import json
import os
import sys
import unittest

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())

    def addFailure(self, test, err):
        if not issubclass(err[0], AssertionError):
            self.addError(test, err)
        else:
            super().addFailure(test, err)

sys.path.insert(0, os.getcwd())
loader = unittest.TestLoader()
suite = loader.discover("tests", pattern="test_*.py")
result = Result()
suite.run(result)
if (loader.errors or result.errors or result.skipped or result.expectedFailures
    or result.unexpectedSuccesses or result.shouldStop or not result.testsRun):
    sys.exit(2)
failed = [case.id() for case, _ in result.failures]
ids = sorted(result.passed + failed)
if len(ids) != result.testsRun:
    sys.exit(2)
print(json.dumps([ids, len(failed)]))
"""

_BOOTSTRAP = (
    "CHILD = "
    + repr(_CHILD)
    + "\n"
    + r"""
import json
import pathlib
import subprocess
import sys
import tempfile

def run_variant(payload, variant, side):
    with tempfile.TemporaryDirectory(dir="/check") as directory:
        root = pathlib.Path(directory)
        files = {**payload["sources"], payload["target"]: payload["variants"][variant],
                 **payload["suites"][side]}
        for name, text in files.items():
            path = root / name
            if not path.resolve().is_relative_to(root):
                sys.exit(2)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        with tempfile.TemporaryFile(dir="/check") as log:
            run = subprocess.run(
                [sys.executable, "-I", "-B", "-c", CHILD], cwd=root,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.DEVNULL,
                timeout=2, check=False, env={"LANG": "C.UTF-8", "HOME": directory})
            if run.returncode != 0 or log.tell() > 8192:
                sys.exit(2)
            log.seek(0)
            ids, failed = json.load(log)
            if ids != payload["expected"][side]:
                sys.exit(2)
            return len(ids), failed

try:
    data = json.load(sys.stdin)
    matrix = {}
    for name in ("baseline", "gold", "near_miss"):
        row = {}
        for side in ("visible", "hidden"):
            row[side], row[side + "_failed"] = run_variant(data, name, side)
        matrix[name] = row
    print(json.dumps(matrix, sort_keys=True))
except subprocess.TimeoutExpired:
    sys.exit(124)
except Exception:
    sys.exit(2)
"""
)


def _parse(output: str, expected: dict[str, int]) -> dict:
    try:
        matrix = json.loads(output)
        if not isinstance(matrix, dict) or matrix.keys() != set(_VARIANTS):
            raise ValueError
        for row in matrix.values():
            if not isinstance(row, dict) or row.keys() != _FIELDS:
                raise ValueError
            if any(type(value) is not int for value in row.values()):
                raise ValueError
            for side in _SUITES:
                if row[side] != expected[side] or not 0 <= row[side + "_failed"] <= row[side]:
                    raise ValueError
        # Only the fixed bootstrap emits this canonical form. Reject extra output
        # and duplicate JSON keys rather than silently accepting the last value.
        if output.strip() != json.dumps(matrix, sort_keys=True):
            raise ValueError
        return matrix
    except (TypeError, ValueError, RecursionError):
        raise RuntimeError("容器返回的验收结果无效或测试数量不完整") from None


def run_oracle(slug: str) -> dict:
    """Run an audited case, or fail closed. Assertion counts are not a verdict."""
    if os.getenv("REPOMIND_VERIFY_SAMPLE") != "1":
        raise RuntimeError("行为验收需显式启用 REPOMIND_VERIFY_SAMPLE=1")
    data, expected = _fixture(slug)
    image = os.getenv("REPOMIND_TEST_IMAGE", "python:3.12-slim-bookworm")
    if not sandbox._IMAGE.fullmatch(image):
        raise RuntimeError("行为验收镜像配置无效")
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("行为验收需要本地 Docker CLI")
    name = "repomind-oracle-" + uuid.uuid4().hex
    command = sandbox._command(docker, image, name)
    if command[-4:] != ["-I", "-B", "-c", sandbox._BOOTSTRAP]:
        raise RuntimeError("容器隔离命令不兼容")
    command[-1] = _BOOTSTRAP
    try:
        code, output = sandbox._bounded_run(command, data)
    except subprocess.TimeoutExpired:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [docker, "rm", "-f", name],
                check=False,
                timeout=4,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        raise RuntimeError("行为验收超过总时限，已请求清理容器") from None
    except (OSError, subprocess.SubprocessError, RuntimeError):
        raise RuntimeError("行为验收容器无法启动") from None
    if code == 124:
        raise RuntimeError("单组行为测试执行超时")
    if code in (125, 126, 127):
        raise RuntimeError("本地 Docker、测试镜像或容器隔离配置不可用")
    if code != 0:
        raise RuntimeError("行为测试出现异常、导入失败、跳过或遗漏")
    return _parse(output, expected)
