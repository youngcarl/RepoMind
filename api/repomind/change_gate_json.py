"""JSON compatibility checks; duplicate keys and nonstandard constants are never accepted."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _invalid(_):
    raise ValueError


def _parse(text):
    return json.loads(
        text,
        object_pairs_hook=_object,
        parse_float=Decimal,
        parse_int=Decimal,
        parse_constant=_invalid,
    )


def _required(schema):
    values = schema.get("required")
    if isinstance(values, list):
        return {v for v in values if isinstance(v, str)}
    return set()


def contracts(old, new):
    errors = (ValueError, RecursionError, InvalidOperation)
    try:
        right = _parse(new)
    except errors as exc:
        yield (
            "JSON_INVALID",
            "block",
            "变更后的 JSON 无法解析、键名重复或嵌套过深。",
            "after",
            getattr(exc, "lineno", 1),
        )
        return
    try:
        left = _parse(old)
    except errors as exc:
        yield (
            "JSON_BASELINE",
            "review",
            "基线 JSON 不可可靠解析，需人工检查。",
            "before",
            getattr(exc, "lineno", 1),
        )
        return

    # One finding per rule per file. A path inside a JSON document may itself be private.
    pending = [(left, right)]
    problems = set()
    while pending:
        a, b = pending.pop()
        if type(a) is not type(b):
            problems.add(("JSON_TYPE", "既有字段或根值的 JSON 类型改变。"))
            continue
        if not isinstance(a, dict):
            continue
        if a.keys() - b.keys():
            problems.add(("JSON_REMOVED", "JSON 对象删除或重命名了既有字段，请检查消费者。"))
        if isinstance(b.get("properties"), dict) and _required(b) - _required(a):
            problems.add(("JSON_REQUIRED", "对象定义新增必填字段，请检查旧请求能否通过。"))
        pending.extend((a[k], b[k]) for k in a.keys() & b.keys())
    for code, message in sorted(problems):
        yield code, "review", message, "after", 1
