"""Exact sizing of the business JSON inside a provider message, not its HTTP envelope."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel

LIMIT = 48_000
PLAN_STEPS = 6
STEP_LENGTH = 300
MAX_EDITS = 6
AFTER_LENGTH = 850
DIAGNOSTIC_LENGTH = 950


def encode(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def edit_payload(task, plan, sources, *, diagnostic=None, edits=()):
    payload = {"task": task, "plan": plan, "sources": sources}
    if diagnostic is not None:
        payload["diagnostic"] = diagnostic
        payload["previous_edits"] = [
            {"path": e["path"], "after": e["after"][:AFTER_LENGTH]} for e in edits
        ]
    return payload


class PayloadBudget(BaseModel):
    limit: int
    source_json: int
    edit_min: int
    edit_max: int
    repair_extra_max: int
    state: Literal["fits", "depends", "over"]

    @property
    def priority(self):
        return {"fits": 2, "depends": 1, "over": 0}[self.state]


# A control code point expands to at most six characters in compact JSON.
# These synthetic strings are length witnesses only, never sent to a provider.
_MIN_PLAN = ["x"]
_MAX_PLAN = ["\0" * STEP_LENGTH] * PLAN_STEPS
_PLAN_DELTA = len(encode(_MAX_PLAN)) - len(encode(_MIN_PLAN))
_EMPTY_SOURCE = len(encode({}))
_REPAIR_DELTA = len(
    encode(
        edit_payload(
            "",
            [],
            {},
            diagnostic="\0" * DIAGNOSTIC_LENGTH,
            edits=[dict(path="", after="\0" * AFTER_LENGTH)] * MAX_EDITS,
        )
    )
) - len(encode(edit_payload("", [], {})))


class Sizer:
    """Memoize repeated slices only for this preview; never share a cache across requests."""

    def __init__(self, prompt: str):
        self.base = len(encode(edit_payload(prompt, _MIN_PLAN, {}))) - _EMPTY_SOURCE
        self.paths = {}
        self.values = {}

    def measure(self, sources: dict[str, str]) -> PayloadBudget:
        # Equal-length slices need not have equal escaping costs.
        size = _EMPTY_SOURCE + max(0, len(sources) - 1)
        longest = 0
        for path, value in sources.items():
            if path not in self.paths:
                self.paths[path] = len(encode(path))
            longest = max(longest, self.paths[path] - 2)
            if value not in self.values:
                self.values[value] = len(encode(value))
            size += self.paths[path] + 1 + self.values[value]
        low = self.base + size
        high = low + _PLAN_DELTA
        return PayloadBudget(
            limit=LIMIT,
            source_json=size,
            edit_min=low,
            edit_max=high,
            repair_extra_max=_REPAIR_DELTA + MAX_EDITS * longest if sources else 0,
            state="over" if low > LIMIT else "fits" if high <= LIMIT else "depends",
        )
