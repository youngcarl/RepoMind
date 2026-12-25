"""Deterministic provider envelopes; this is a contract test, not an inference engine."""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from .cases import Case


@dataclass(frozen=True)
class Expected:
    calls: int
    patch: str
    failure: str | None = None

    @property
    def status(self):
        return "failed" if self.failure else "pending_review"


SCENARIOS = {
    "direct": Expected(2, "gold"),
    "repair": Expected(3, "gold"),
    "near_miss": Expected(2, "near_miss"),
    "out_of_scope": Expected(2, "none", "edit_scope"),
    "malformed": Expected(1, "none", "provider_protocol"),
    "rate_limit": Expected(1, "none", "provider_rate_limit"),
}
ADAPTERS = ("openai", "anthropic")
BASE_URL = "https://fixture.invalid"
MODEL = "repomind-contract-fixture"


def _contains(value, needle):
    if isinstance(value, str):
        return needle in value
    if isinstance(value, list):
        return any(_contains(v, needle) for v in value)
    if isinstance(value, dict):
        return any(needle in k or _contains(v, needle) for k, v in value.items())
    return False


class Replay:
    """Reject contract drift, including exposure of the held-out test harness."""

    def __init__(self, case: Case, scenario: str, adapter: str):
        self.case = case
        self.scenario = scenario
        self.adapter = adapter
        self.calls = 0
        self.issues: list[str] = []

    def _check(self, condition, code):
        if not condition and code not in self.issues:
            self.issues.append(code)

    def _inspect(self, request: httpx.Request):
        case = self.case
        anthropic = self.adapter == "anthropic"
        suffix = "/v1/messages" if anthropic else "/chat/completions"
        self._check(request.method == "POST" and str(request.url) == BASE_URL + suffix, "route")
        body = json.loads(request.content)
        self._check(body["model"] == MODEL, "model")
        fields = {"messages", "model", "max_tokens"} | ({"system"} if anthropic else set())
        self._check(set(body) == fields, "envelope")
        header = "x-api-key" if anthropic else "Authorization"
        expected = "fixture-only" if anthropic else "Bearer fixture-only"
        self._check(request.headers.get(header) == expected, "auth_adapter")
        messages = body["messages"]
        roles = ["user"] if anthropic else ["system", "user"]
        self._check([m["role"] for m in messages] == roles, "roles")
        system = body["system"] if anthropic else messages[0]["content"]
        self._check(bool(system) and case.prompt not in system, "system_boundary")
        payload = json.loads(messages[-1]["content"])
        self._check(payload["task"] == case.prompt, "task")
        self._check(
            not _contains(payload, case.hidden) and not _contains(body, case.hidden), "held_out"
        )
        if self.calls == 1:
            allowed = {"task", "inventory", "evidence", "candidate_tests", "import_edges"}
            self._check(set(payload) == allowed, "plan_fields")
            self._check(set(payload["inventory"]) == set(case.files), "inventory")
            evidence = payload["evidence"]
            self._check(
                len(evidence) <= 8
                and all(
                    ref["path"] in case.files
                    and len(ref["snippet"]) <= 1100
                    and ref["snippet"] in case.files[ref["path"]]
                    for ref in evidence
                ),
                "retrieval_context",
            )
        else:
            allowed = {"task", "plan", "sources"}
            if self.calls == 3:
                allowed |= {"diagnostic", "previous_edits"}
                self._check(
                    self.scenario == "repair"
                    and bool(payload["diagnostic"])
                    and payload["previous_edits"] == [{"path": case.target, "after": ")"}],
                    "repair_context",
                )
            self._check(set(payload) == allowed, "edit_fields")
            self._check(
                payload["sources"] == {case.target: case.files[case.target]}, "source_boundary"
            )

    def __call__(self, request: httpx.Request):
        self.calls += 1
        if self.calls > SCENARIOS[self.scenario].calls:
            self.issues.append("extra_call")
            return httpx.Response(500)
        try:
            self._inspect(request)
        except (ValueError, KeyError, IndexError, TypeError):
            self.issues.append("request_shape")
            return httpx.Response(400)
        if self.scenario == "rate_limit":
            return httpx.Response(429, text="fixture error body must not reach the trace")
        case = self.case
        if self.calls == 1:
            answer = {"plan": ["核对需求与边界条件", "精确替换业务规则"], "paths": [case.target]}
            if self.scenario == "malformed":
                answer["paths"] = case.target  # invalid, must not silently coerce to a list
        else:
            path = case.target
            after = case.after
            if self.scenario == "repair" and self.calls == 2:
                after = ")"  # syntax failure; second proposal must use original source
            elif self.scenario == "near_miss":
                after = case.near_miss
            elif self.scenario == "out_of_scope":
                path = next(p for p in sorted(case.files) if p != case.target)
            answer = {
                "summary": case.title,
                "edits": [{"path": path, "before": case.before, "after": after}],
            }
        text = json.dumps(answer, ensure_ascii=False)
        if self.adapter == "anthropic":
            return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
