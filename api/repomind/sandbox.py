"""Review bounded edits against one immutable snapshot; never execute it on the host."""

from __future__ import annotations

import ast
import difflib
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections import Counter, defaultdict, deque
from contextlib import suppress
from json import dumps
from pathlib import PurePosixPath

from .indexer import is_complex_python, is_safe_path, is_sensitive
from .sample import SAMPLE_FILES

MAX_EDITS = 6
MAX_CHANGED = 4
MAX_TEXT_BYTES = 8 * 1024
MAX_PATCH_BYTES = 64 * 1024
MAX_FILE_BYTES = 128 * 1024
MAX_FILE_LINES = 8_000
MAX_OUTPUT_BYTES = 8 * 1024
MAX_SECONDS = 20

_BASELINE = SAMPLE_FILES.copy()
_IMAGE = re.compile(r"[a-zA-Z0-9][\w./:-]{0,220}(?:@sha256:[0-9a-f]{64})?", re.ASCII)
_FORBIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ufeff]")


def _length(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError:
        raise ValueError("补丁含无效的 Unicode 字符") from None


def _lines(value: str) -> list[str]:
    """Git splits on LF, not on every Unicode separator in str.splitlines()."""
    *lines, tail = value.split("\n")
    return [line + "\n" for line in lines] + ([tail] if tail else [])


def _path_ok(path: str) -> bool:
    return isinstance(path, str) and is_safe_path(path) and not _FORBIDDEN.search(path)


# Unified diffs use one-based starts, except for empty ranges, whose start is
# the preceding line. Keep numbers bounded before even attempting int().
_NUMBER = r"(0|[1-9][0-9]{0,3})"
_HUNK = re.compile(rf"@@ -{_NUMBER}(?:,{_NUMBER})? \+{_NUMBER}(?:,{_NUMBER})? @@")
_NO_LF = r"\ No newline at end of file"


def _header_path(path: str) -> str:
    # TAB terminates paths with spaces unambiguously in traditional unified diffs.
    return path + ("\t" if " " in path else "")


def _hunk_range(start: str, count: str | None) -> tuple[int, int]:
    size = int(count) if count is not None else 1
    offset = int(start) - int(size != 0)
    if offset < 0 or offset + size > MAX_FILE_LINES:
        raise ValueError("补丁区块行号超出文件范围")
    return offset, size


def _read_hunk(lines: deque[str], previous: tuple[int, int]) -> tuple[int, int]:
    header = _HUNK.fullmatch(lines.popleft())
    if not header:
        raise ValueError("补丁区块头无效")
    old, removed = _hunk_range(header[1], header[2])
    new, added = _hunk_range(header[3], header[4])
    # Between hunks the number of unmodified lines must agree on both sides.
    if old < previous[0] or old - previous[0] != new - previous[1]:
        raise ValueError("补丁区块重叠或行号不连续")

    before, after = [], []
    no_lf = False
    while len(before) < removed or len(after) < added:
        # Even '--- a/...' / '+++ b/...' are file CONTENT until the counts run out.
        row = lines.popleft() if lines else ""
        if not row or row[0] not in " +-":
            raise ValueError("补丁区块不完整或行前缀无效")
        kind, text = row[0], row[1:] + "\n"
        if lines and lines[0] == _NO_LF:
            lines.popleft()
            no_lf = True
            if (
                len(row) == 1
                or (kind != "+" and len(before) + 1 != removed)
                or (kind != "-" and len(after) + 1 != added)
            ):
                raise ValueError("补丁文件末尾标记位置无效")
            text = row[1:]
        if kind != "+":
            before.append(text)
        if kind != "-":
            after.append(text)
        if len(before) > removed or len(after) > added:
            raise ValueError("补丁区块行数与声明不符")
    if before == after:
        raise ValueError("补丁区块没有产生变更")
    if no_lf and lines and lines[0].startswith("@@"):
        raise ValueError("文件末尾标记后不能再包含区块")
    return old + removed, new + added


def changed_paths(patch: str) -> list[str]:
    """Validate RepoMind's unified-diff framing, not applicability to a source tree."""
    if (
        not isinstance(patch, str)
        or not patch.endswith("\n")
        or len(patch) > MAX_PATCH_BYTES
        or _length(patch) > MAX_PATCH_BYTES
        or _FORBIDDEN.search(patch)
    ):
        raise ValueError("补丁无效、超过大小限制或包含控制字符")
    lines = deque(patch[:-1].split("\n"))
    paths: list[str] = []
    seen: set[str] = set()
    while lines:
        if len(paths) >= MAX_CHANGED or len(lines) < 3 or not lines[0].startswith("--- a/"):
            raise ValueError("补丁文件头无效或文件数超限")
        raw = lines.popleft()[6:]
        path = raw.removesuffix("\t")
        if not _path_ok(path) or raw != _header_path(path) or lines.popleft() != "+++ b/" + raw:
            raise ValueError("补丁文件路径不安全或前后不一致")
        key = path.casefold()
        if key in seen or any(key.startswith(p + "/") or p.startswith(key + "/") for p in seen):
            raise ValueError("补丁文件路径重复或冲突")
        paths.append(path)
        seen.add(key)
        previous = _read_hunk(lines, (0, 0))
        while lines and lines[0].startswith("@@"):
            previous = _read_hunk(lines, previous)
    return paths


def _patch(files: dict[str, str], updated: dict[str, str]) -> tuple[list[str], str]:
    if files.keys() != updated.keys():
        raise ValueError("只能修改已有文件，禁止新建、重命名或删除")
    paths = sorted(path for path in files if files[path] != updated[path])
    if not paths:
        raise ValueError("补丁没有产生有效变更")
    if len(paths) > MAX_CHANGED:
        raise ValueError("一次最多修改 4 个文件")

    chunks = []
    for path in paths:
        if not _path_ok(path):
            raise ValueError("变更路径不在允许范围内")
        old, new = files[path], updated[path]
        for value in (old, new):
            if not isinstance(value, str) or _FORBIDDEN.search(value):
                raise ValueError("文件必须使用 LF 换行且不能包含控制字符")
            line_count = value.count("\n") + int(bool(value) and not value.endswith("\n"))
            if _length(value) > MAX_FILE_BYTES or line_count > MAX_FILE_LINES:
                raise ValueError("单个变更文件上限为 128 KiB 或 8,000 行")
        if is_sensitive(new):
            raise ValueError("变更内容疑似包含凭据，请先移除敏感数据")

        header = _header_path(path)
        delta = difflib.unified_diff(_lines(old), _lines(new), f"a/{header}", f"b/{header}")
        for line in delta:
            chunks.append(
                line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
            )

    patch = "".join(chunks)
    if _length(patch) > MAX_PATCH_BYTES:
        raise ValueError("补丁超过 64 KiB，请拆分需求")
    return paths, patch


def validate_edits(files: dict[str, str], edits: list[dict]) -> tuple[dict[str, str], str]:
    """Resolve all anchors against the *original* files before applying any replacement."""
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError("需要 1 至 6 处精确替换")
    spans: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for edit in edits:
        if not isinstance(edit, dict) or edit.keys() != {"path", "before", "after"}:
            raise ValueError("替换项必须仅包含 path、before、after")
        path, before, after = edit["path"], edit["before"], edit["after"]
        if not _path_ok(path) or path not in files:
            raise ValueError("替换目标不是仓库内可修改的已有文件")
        if (
            not isinstance(before, str)
            or not isinstance(after, str)
            or before == after
            or not before
        ):
            raise ValueError("替换锚点必须非空，替换后内容应有变化")
        if max(_length(before), _length(after)) > MAX_TEXT_BYTES:
            raise ValueError("单处替换的原文和新内容分别不得超过 8 KiB")
        text = files[path]
        start = text.find(before)
        if start < 0 or text.find(before, start + 1) >= 0:
            raise ValueError(f"{path}：原文锚点缺失或不唯一，请加入足够的原始上下文")
        spans[path].append((start, start + len(before), after))

    updated = files.copy()
    for path, replacements in spans.items():
        text = files[path]
        boundary = len(text)
        for start, end, after in sorted(replacements, reverse=True):
            if end > boundary:
                raise ValueError(f"{path}：替换范围重叠，请合并为一次编辑")
            text = text[:start] + after + text[end:]
            boundary = start
        updated[path] = text
    return updated, _patch(files, updated)[1]


_RISKY_MODULES = {
    "ctypes",
    "ftplib",
    "http",
    "httpx",
    "multiprocessing",
    "pickle",
    "requests",
    "shutil",
    "socket",
    "subprocess",
    "telnetlib",
    "urllib",
    "webbrowser",
}
_RISKY_CALLS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "import_module",
    "exec_module",
    "open",
    "system",
    "popen",
    "spawn",
    "fork",
    "kill",
    "unlink",
    "rmtree",
    "remove",
    "rmdir",
    "write_bytes",
    "write_text",
    "getenv",
    "environ",
    "connect",
    "urlopen",
}


def _signals(tree: ast.AST) -> tuple[Counter[str], Counter[str]]:
    """Conservative review hints, not a proof of safety or a sandbox."""
    risks: Counter[str] = Counter()
    tests: Counter[str] = Counter()
    for node in ast.walk(tree):
        modules = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
            if node.module in ("os", "builtins"):
                risks.update(alias.name for alias in node.names if alias.name in _RISKY_CALLS)
        elif isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "id", getattr(func, "attr", None))
            if name in _RISKY_CALLS:
                risks[name] += 1
        elif isinstance(node, ast.Attribute) and node.attr == "environ":
            risks[node.attr] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            tests[node.name] += 1
        risks.update(
            root for module in modules if (root := module.partition(".")[0]) in _RISKY_MODULES
        )
    return risks, tests


def _inspect_python(path: str, old: str, new: str) -> list[str]:
    if is_complex_python(new):
        raise ValueError("语法或复杂度超限")
    parsed = ast.parse(new, path)
    # Compilation catches context errors that ast.parse alone accepts (e.g. top-level return).
    compile(parsed, path, "exec", dont_inherit=True)
    risks, tests = _signals(parsed)
    try:
        if is_complex_python(old):
            raise ValueError("基线语法或复杂度超限")
        old_risks, old_tests = _signals(ast.parse(old, path))
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        old_risks, old_tests = Counter(), Counter()
    reasons = []
    if new_risks := risks - old_risks:
        reasons.append(f"{path}：新增高风险操作 {', '.join(sorted(new_risks))}")
    if old_tests - tests:
        reasons.append(f"{path}：检测到已有测试被删除或改名")
    return reasons


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def verify(
    files: dict[str, str], updated: dict[str, str], *, run_tests: bool = False
) -> list[dict]:
    """Run review gates in order. A skipped check never masquerades as a test pass."""
    try:
        paths, patch = _patch(files, updated)
    except ValueError as exc:
        return [
            _check("变更边界", "failed", str(exc)),
            *[
                _check(name, "skipped", "变更边界检查未通过")
                for name in ("Python 语法", "风险扫描", "容器测试")
            ],
        ]
    checks = [
        _check(
            "变更边界",
            "passed",
            f"修改 {len(paths)} 个已有文件 · 补丁 {_length(patch):,} B",
        )
    ]
    py_paths = [path for path in paths if PurePosixPath(path).suffix.lower() in (".py", ".pyi")]
    issues: list[str] = []
    errors: list[str] = []
    for path in py_paths:
        try:
            issues.extend(_inspect_python(path, files[path], updated[path]))
        except (SyntaxError, ValueError, RecursionError, OverflowError) as exc:
            line = getattr(exc, "lineno", None)
            where = f"{path}:{line}" if line else path
            errors.append(f"{where} · {getattr(exc, 'msg', '语法无效或表达式嵌套过深')}")
    if errors:
        checks.append(_check("Python 语法", "failed", "；".join(errors)[:500]))
        checks.append(_check("风险扫描", "skipped", "无法完整解析 Python 变更"))
    elif not py_paths:
        checks.append(_check("Python 语法", "skipped", "未修改 Python 文件"))
        checks.append(_check("风险扫描", "skipped", "当前仅支持 Python AST 风险规则"))
    else:
        checks.append(
            _check(
                "Python 语法",
                "passed",
                f"{len(py_paths)} 个 Python 文件通过解析与编译检查",
            )
        )
        checks.append(
            _check("风险扫描", "failed", "；".join(issues)[:500])
            if issues
            else _check("风险扫描", "passed", "Python 变更未触发新增敏感调用或测试删除规则")
        )

    if any(c["status"] == "failed" for c in checks):
        test = _check("容器测试", "skipped", "静态检查未通过")
    elif not run_tests:
        test = _check("容器测试", "skipped", "未启用隔离容器，仅执行静态检查")
    elif files != _BASELINE:
        test = _check("容器测试", "skipped", "仅内置示例可执行测试，导入仓库只做静态检查")
    else:
        test = _docker_test(updated)
    return [*checks, test]


# Only this fixed bootstrap is a command argument. Source arrives over stdin, never as a
# shell fragment, environment variable, bind mount or dynamically constructed command.
_BOOTSTRAP = r"""
import json
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path("/check")
for name, body in json.load(sys.stdin).items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
child = '''
import sys, unittest
sys.path.insert(0, '/check')
suite = unittest.defaultTestLoader.discover('tests')
result = unittest.TextTestRunner(verbosity=1).run(suite)
if result.testsRun < 8 or result.skipped:
    print('Regression suite missing or skipped', file=sys.stderr)
    sys.exit(2)
sys.exit(0 if result.wasSuccessful() else 1)
'''
with tempfile.TemporaryFile(dir=root) as log:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", child],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            timeout=8, env={"LANG": "C.UTF-8", "HOME": str(root)},
        )
    except subprocess.TimeoutExpired:
        sys.exit(124)
    log.seek(max(0, log.tell() - 2400))
    summary = log.read().decode("utf-8", "replace")
    print(summary, end="")
    sys.exit(0 if result.returncode == 0 and summary.rstrip().endswith("\nOK") else 1)
"""


def _command(docker: str, image: str, name: str) -> list[str]:
    args = [
        docker,
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--interactive",
        "--network=none",
        "--ipc=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--read-only",
        "--log-driver=none",
        "--memory=128m",
        "--memory-swap=128m",
        "--cpus=0.5",
        "--pids-limit=24",
        "--ulimit=nofile=128:128",
        "--ulimit=core=0:0",
        "--ulimit=fsize=1048576:1048576",
        "--tmpfs=/check:rw,noexec,nosuid,nodev,uid=65534,gid=65534,mode=0700,size=8m",
        "--workdir=/check",
        "--entrypoint=/usr/local/bin/python",
    ]
    # Docker clients may have proxy credentials configured globally. Explicitly unset them.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "FTP_PROXY"):
        args.extend((f"--env={key}=", f"--env={key.lower()}="))
    return [*args, image, "-I", "-B", "-c", _BOOTSTRAP]


def _bounded_run(args: list[str], data: bytes) -> tuple[int, str]:
    """Drain both pipes concurrently. Only a fixed-size diagnostic tail lives on the host."""
    tail = bytearray()
    with subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:

        def send() -> None:
            with suppress(OSError), proc.stdin:
                proc.stdin.write(data)

        def read() -> None:
            with suppress(OSError):
                while chunk := proc.stdout.read(4096):
                    tail.extend(chunk)
                    del tail[:-MAX_OUTPUT_BYTES]

        writer = threading.Thread(target=send, daemon=True)
        reader = threading.Thread(target=read, daemon=True)
        writer.start()
        reader.start()
        try:
            code = proc.wait(timeout=MAX_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        finally:
            writer.join(timeout=1)
            reader.join(timeout=1)
    return code, tail.decode("utf-8", errors="replace")


def _docker_test(updated: dict[str, str]) -> dict:
    image = os.getenv("REPOMIND_TEST_IMAGE", "python:3.12-slim-bookworm")
    if not _IMAGE.fullmatch(image):
        return _check("容器测试", "skipped", "镜像配置无效，请检查 REPOMIND_TEST_IMAGE")
    docker = shutil.which("docker")
    if not docker:
        return _check("容器测试", "skipped", "Docker CLI 不可用，未运行测试")
    name = "repomind-check-" + uuid.uuid4().hex
    try:
        code, output = _bounded_run(
            _command(docker, image, name),
            dumps(updated, ensure_ascii=False).encode("utf-8"),
        )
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
        return _check("容器测试", "failed", "容器启动或执行超时，已请求清理")
    except OSError:
        return _check("容器测试", "skipped", "Docker CLI 无法启动")
    if code in (125, 126, 127):
        return _check(
            "容器测试",
            "skipped",
            "Docker 服务、本地镜像或隔离参数不可用；未自动拉取镜像",
        )
    if code == 124:
        return _check("容器测试", "failed", "测试执行超过 8 秒")
    clean = _FORBIDDEN.sub("", output.replace("\r\n", "\n")).strip()
    match = re.search(r"Ran ([0-9]{1,6}) tests in ([0-9]+(?:\.[0-9]+)?)s\s+OK\Z", clean)
    if code == 0 and match and int(match[1]) >= 8:
        return _check("容器测试", "passed", f"unittest · {match[1]} 项通过 · {match[2]} s")
    detail = "已隐藏疑似敏感测试输出" if is_sensitive(clean) else clean[-1400:]
    return _check("容器测试", "failed", detail or "测试异常退出，未收到有效结果")
