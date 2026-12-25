"""Completion policy for the two non-streaming adapters. Never reflect response data."""

import json
import math

PROTOCOL = "模型输出不符合结构化协议，请重试"
TRUNCATED = "模型输出被截断，未采纳本次结果"
REFUSED = "模型拒绝或过滤了本次请求，未采纳输出"
TOOL = "模型请求了未启用的工具操作，已停止"
CODES = {
    PROTOCOL: "provider_protocol",
    TRUNCATED: "provider_truncated",
    REFUSED: "provider_refused",
    TOOL: "provider_tool",
}
# Only these exact strings can populate diagnosis.stage. Older records stay unlabelled.
LABEL = {"planning": "规划", "edit": "编辑", "repair": "修正"}
STAGED = {
    f"{label}阶段：{message}": (code, stage)
    for stage, label in LABEL.items()
    for message, code in CODES.items()
}


class ProviderError(Exception):
    """Safe to surface to the developer."""


class DuplicateField(ValueError):
    """Safe protocol diagnostic: never include key names or response bytes."""


def _distinct(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateField
        result[key] = value
    return result


def _finite(value):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError
    return n


def parse(text):
    """No last-key-wins in either envelope or answer, including nested objects."""
    return json.loads(
        text, object_pairs_hook=_distinct, parse_float=_finite, parse_constant=_finite
    )


def _completion(reason, normal):
    # Omitting the marker is allowed for compatible servers. Explicit null,
    # partial responses and unknown stop markers are not a completed turn.
    if reason in ("length", "max_tokens", "model_context_window_exceeded"):
        raise ProviderError(TRUNCATED)
    if reason in ("refusal", "content_filter"):
        raise ProviderError(REFUSED)
    if reason in ("tool_calls", "function_call", "tool_use"):
        raise ProviderError(TOOL)
    if reason != normal:
        raise ValueError


def _openai(data):
    choices = data["choices"]
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError
    choice = choices[0]
    _completion(choice.get("finish_reason", "stop"), "stop")
    msg = choice["message"]
    if msg.get("role", "assistant") != "assistant":
        raise ValueError
    if msg.get("refusal") not in (None, ""):
        raise ProviderError(REFUSED)
    if msg.get("tool_calls") not in (None, []) or msg.get("function_call") is not None:
        raise ProviderError(TOOL)
    return msg["content"]


def _anthropic(data):
    _completion(data.get("stop_reason", "end_turn"), "end_turn")
    blocks = data["content"]
    if data.get("role", "assistant") != "assistant" or not isinstance(blocks, list):
        raise ValueError
    text = []
    for block in blocks:
        kind = block["type"]
        if kind in ("thinking", "redacted_thinking"):
            continue
        if kind in ("tool_use", "server_tool_use", "tool_result"):
            raise ProviderError(TOOL)
        if kind != "text":
            raise ValueError
        text.append(block["text"])
    return "".join(text)


def completion_text(data, anthropic):
    if data.get("error") is not None:
        raise ValueError
    raw = _anthropic(data) if anthropic else _openai(data)
    if not isinstance(raw, str):
        raise ValueError
    return raw


def answer(data, anthropic):
    raw = completion_text(data, anthropic)
    # Peel one optional whole-answer fence. No searching inside partial text.
    raw = raw.strip()
    fence = chr(96) * 3
    if raw.startswith(fence) and raw.endswith(fence):
        raw = raw[3:-3].removeprefix("json").strip()
    return parse(raw)
