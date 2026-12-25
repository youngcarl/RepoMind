"""An optional trusted CI policy may only raise the gate, never suppress findings."""

from __future__ import annotations

from . import indexer
from .change_gate_json import _parse

SCHEMA = "repomind.gate-policy/v1"
MAX_POLICY_BYTES = 16 * 1024


def normalize(value):
    if value is None:
        value = {"schema": SCHEMA}
    if (
        not isinstance(value, dict)
        or value.get("schema") != SCHEMA
        or set(value) - {"schema", "review_paths", "block_paths"}
    ):
        raise ValueError("未知策略字段或版本。")
    result = {"schema": SCHEMA}
    for key in ("review_paths", "block_paths"):
        paths = value.get(key, [])
        if not isinstance(paths, list) or len(paths) > 32:
            raise ValueError("每类策略最多支持 32 条路径。")
        for path in paths:
            if (
                not isinstance(path, str)
                or not 0 < len(path) <= indexer.MAX_PATH
                or not indexer.is_safe_path(path.removesuffix("/"))
            ):
                raise ValueError("策略必须使用仓库内的精确文件名或以斜杠结尾的目录。")
        result[key] = sorted(set(paths))
    return result


def read(raw: bytes):
    if not 0 < len(raw) <= MAX_POLICY_BYTES:
        raise ValueError("策略超出大小限制。")
    try:
        value = _parse(raw.decode("utf-8"))
    except (ValueError, RecursionError, ArithmeticError):
        raise ValueError("无效的 JSON 策略。") from None
    if value is None:
        raise ValueError("策略不能为空。")
    return normalize(value)


def protected(path, policy):
    for severity in ("block", "review"):
        for item in policy[severity + "_paths"]:
            if path == item or (item.endswith("/") and path.startswith(item)):
                return severity
    return None
