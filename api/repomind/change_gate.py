"""Offline change gate: compare bounded snapshots; never import or run their source."""

from __future__ import annotations

import ast
import warnings
from hashlib import sha256
from typing import Literal, TypedDict

from . import change_gate_policy, indexer, materialize, sandbox
from .snapshots import digest

SCHEMA = "repomind.gate/v1"
_LIMIT = 100


class Finding(TypedDict):
    code: str
    severity: Literal["review", "block"]
    path: str
    line: int
    side: Literal["before", "after"]
    message: str


def _item(code, severity, path, line, message, side="after") -> Finding:
    return Finding(
        code=code, severity=severity, path=path, line=max(1, line or 1), side=side, message=message
    )


def _tree(source: str) -> ast.Module:
    if indexer.is_complex_python(source):
        raise ValueError
    tree = ast.parse(source)
    # Detect e.g. module-level return. No bytecode is ever executed.
    compile(tree, "<change>", "exec", dont_inherit=True)
    return tree


def _python(path, old, new):
    errors = (SyntaxError, RecursionError, ValueError, OverflowError)
    try:
        after = _tree(new)
    except errors as exc:
        yield _item(
            "PY_INVALID",
            "block",
            path,
            getattr(exc, "lineno", 1),
            "变更后的 Python 代码无法编译或超出分析限制。",
        )
        return
    try:
        before = _tree(old)
    except errors:
        if sandbox._signals(after)[0]:
            yield _item(
                "PY_RISK",
                "block",
                path,
                1,
                "变更中存在高风险操作，但基线不可用，无法排除新增风险。",
            )
        yield _item("PY_BASELINE", "review", path, 1, "基线未能解析，需人工复核差异。", "before")
        return
    from .change_gate_python import compatibility, suppressions

    for line in suppressions(old, new):
        yield _item(
            "PY_SUPPRESS",
            "review",
            path,
            line,
            "新增或改写检查豁免注释，确认覆盖率或静态检查未被弱化。",
        )
    for code, line, message, side in compatibility(before, after):
        yield _item(code, "review", path, line, message, side)
    if sandbox._signals(after)[0] - sandbox._signals(before)[0]:
        yield _item("PY_RISK", "block", path, 1, "文件内高风险调用或导入数量增加，请核实用途。")


_TEST_RULES = {
    "removed": ("block", "已有测试定义消失或改名。"),
    "trivial_added": ("block", "测试新增恒真或同值比较，请恢复有效断言。"),
    "unreachable_added": ("block", "测试新增返回语句之后的不可达断言。"),
    "fewer_assertions": ("review", "测试断言数量下降，请核查覆盖范围。"),
    "skip_added": ("review", "测试新增跳过或预期失败标记。"),
    "empty_added": ("review", "新测试未发现可识别的断言。"),
    "ambiguous": ("review", "测试存在同名定义，请核查实际收集范围。"),
}


def _tests(paths, before, after):
    from . import test_changes
    from .proposal import Proposal

    report = test_changes.analyze(Proposal("", "", "", "", before, after))
    for item in report["items"]:
        side = "after" if item["after"] else "before"
        for signal in item["signals"]:
            severity, message = _TEST_RULES[signal]
            yield _item(
                "TEST_" + signal.upper(), severity, item["path"], item[side]["start"], message, side
            )
    if report["omitted"]:
        # An omitted test might carry a blocker. Never infer safety from a capped summary.
        first = next(path for path in paths if path.lower().endswith((".py", ".pyi")))
        yield _item("TEST_LIMIT", "block", first, 1, "待比较测试过多，请拆分变更后重审。")


def _scan(paths, before, after):
    if any(path.lower().endswith((".py", ".pyi")) for path in paths):
        yield from _tests(paths, before, after)
    for path in paths:
        if path.lower().endswith((".py", ".pyi")):
            yield from _python(path, before[path], after[path])
        elif path.lower().endswith(".json"):
            from .change_gate_json import contracts

            for code, severity, message, side, line in contracts(before[path], after[path]):
                yield _item(code, severity, path, line, message, side)
        else:
            yield _item("UNSUPPORTED", "review", path, 1, "该文件类型尚无语义规则，请人工核查。")


def assess(before: dict[str, str], after: dict[str, str], *, policy: dict | None = None) -> dict:
    """Check a proposed existing-file change, raising ValueError on invalid input."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("需要两份快照")
    materialize._check_snapshot(before, set())
    materialize._check_snapshot(after, set())
    paths, patch = sandbox._patch(before, after)
    rules = change_gate_policy.normalize(policy)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        items = list(_scan(paths, before, after))
    for path in paths:
        if severity := change_gate_policy.protected(path, rules):
            items.append(
                _item("POLICY_PATH", severity, path, 1, "变更涉及受保护路径，须依照团队策略处理。")
            )
    items.sort(key=lambda f: (f["severity"] != "block", f["path"], f["line"], f["side"], f["code"]))
    return dict(
        schema=SCHEMA,
        verdict=items[0]["severity"] if items else "pass",
        total=len(items),
        findings=items[:_LIMIT],
        omitted=max(0, len(items) - _LIMIT),
        changed=paths,
        policy_digest=digest(rules),
        base_revision=digest(before),
        result_revision=digest(after),
        patch_sha256=sha256(patch.encode()).hexdigest(),
        executed_tests=False,
    )
