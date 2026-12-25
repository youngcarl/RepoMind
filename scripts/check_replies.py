"""Reproducible 54-case completion gate. No API keys, network, model calls or source files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from repomind.config import Config  # noqa: E402
from repomind.diagnostics import diagnosis  # noqa: E402
from repomind.provider import Proposal, ProviderError, Remote, Selection  # noqa: E402

PROTOCOL = "provider_protocol"
GOLD = {
    Selection: {"plan": ["定位文件", "修正输出"], "paths": ["billing.py"]},
    Proposal: {
        "summary": "修改输出",
        "edits": [{"path": "billing.py", "before": "return 1", "after": "return 2"}],
    },
}


def cases(adapter, schema):
    ant = adapter == "anthropic"
    text = json.dumps(GOLD[schema], ensure_ascii=False)
    meters = (
        dict(input_tokens=7, output_tokens=4) if ant else dict(prompt_tokens=7, completion_tokens=4)
    )

    def envelope(answer=text, reason="normal", role="assistant", action=None):
        if ant:
            data = {"content": [{"type": "text", "text": answer}]}
            if reason:
                data["stop_reason"] = "end_turn" if reason == "normal" else reason
            if role:
                data["role"] = role
            if action:
                data["content"].append(action)
        else:
            message = {"content": answer}
            if role:
                message["role"] = role
            if action:
                message.update(action)
            choice = {"message": message}
            if reason:
                choice["finish_reason"] = "stop" if reason == "normal" else reason
            data = {"choices": [choice]}
        return {**data, "usage": meters}

    fence = chr(96) * 3
    yield "complete", envelope(), "accept"
    yield "compatible-no-stop", envelope(reason=None, role=None), "accept"
    yield "fenced", envelope(fence + "json\n" + text + "\n" + fence), "accept"
    if ant:
        blocks = [dict(type="text", text=x) for x in (text[:23], text[23:])]
        yield "split-text", dict(envelope(), content=blocks), "accept"
    limit = "max_tokens" if ant else "length"
    deny = "refusal" if ant else "content_filter"
    yield "explicit-limit", envelope(reason=limit), "provider_truncated"
    yield "explicit-refusal", envelope(reason=deny), "provider_refused"
    yield "non-assistant", envelope(role="user"), PROTOCOL
    tool = (
        dict(type="tool_use", name="fixture", input={})
        if ant
        else dict(tool_calls=[{"id": "synthetic"}])
    )
    action = envelope(reason="tool_use" if ant else "tool_calls", action=tool)
    yield "tool-action", action, "provider_tool"
    if not ant:
        data = envelope()
        yield "ambiguous-choice", dict(data, choices=data["choices"] * 2), PROTOCOL
        yield "refusal-field", envelope(action={"refusal": "declined"}), "provider_refused"
    duplicate = '"paths":["unrelated.py"],' if schema is Selection else '"summary":"ambiguous",'
    yield "duplicate-answer-key", envelope("{" + duplicate + text[1:]), PROTOCOL
    outer = '"content":[],' if ant else '"choices":[],'
    yield "duplicate-envelope-key", "{" + outer + json.dumps(envelope())[1:], PROTOCOL
    yield "trailing-answer", envelope(text + "\n{}"), PROTOCOL
    yield "malformed-json", envelope('{"partial": '), PROTOCOL
    yield "unknown-inner-field", envelope(json.dumps(dict(GOLD[schema], extra=12))), PROTOCOL


def check(adapter, schema, case, data, expected):
    calls, usage = [], []
    raw = data if isinstance(data, str) else json.dumps(data)
    cfg = Config(
        provider=adapter, base_url="https://fixture.invalid", key="synthetic", model="fixed"
    )

    def respond(req):
        if req.url.host != "fixture.invalid":
            raise RuntimeError("Unexpected test URL")
        calls.append(req.method)
        return httpx.Response(200, content=raw)

    client = Remote(cfg, usage.append, httpx.MockTransport(respond))
    try:
        value = client.ask("fixture", {"task": "test"}, schema)
        outcome = "accept" if value.model_dump() == GOLD[schema] else "wrong_payload"
    except ProviderError as exc:
        task = SimpleNamespace(status="failed", error=str(exc), checks=[])
        outcome = diagnosis(task)["code"]
    # Ambiguous outer JSON has no trustworthy usage object. An invalid inner
    # answer in a valid envelope should still retain the reported token counts.
    known = int(case != "duplicate-envelope-key")
    meter = dict(calls=1, reported_calls=known, input_tokens=7 * known, output_tokens=4 * known)
    accounted = calls == ["POST"] and bool(usage) and usage[-1] == meter
    return dict(
        adapter=adapter,
        schema=schema.__name__,
        case=case,
        expected=expected,
        outcome=outcome,
        accounted=accounted,
        passed=outcome == expected and accounted,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit labels and outcomes only")
    options = parser.parse_args()
    rows = [
        check(adapter, schema, *case)
        for adapter in ("openai", "anthropic")
        for schema in GOLD
        for case in cases(adapter, schema)
    ]
    count = sum(r["passed"] for r in rows)
    unique = {(r["adapter"], r["schema"], r["case"]) for r in rows}
    if options.json:
        print(json.dumps(dict(mock=True, passed=count, total=len(rows), cases=rows), indent=2))
    else:
        for row in rows:
            if not row["passed"]:
                print("Mismatch:", row)
        print(f"Provider completion gate: {count}/{len(rows)} mock replies. No live inference.")
    return 0 if count == len(unique) == len(rows) == 54 else 1


if __name__ == "__main__":
    raise SystemExit(main())
