"""Observable behavior plans. Never load tests, prior runs or reference edits."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field


class BehaviorPlan(BaseModel):
    """Checked at the API boundary; existing timeline stays a list of short steps."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    paths: list[str] = Field(min_length=1, max_length=6)
    entry: str = Field(min_length=1, max_length=230)
    outcome: str = Field(min_length=1, max_length=230)
    preserve: str = Field(min_length=1, max_length=230)
    boundary: str = Field(min_length=1, max_length=230)
    implementation: str = Field(min_length=1, max_length=230)

    @property
    def plan(self):
        return [
            f"调用入口 · {self.entry}",
            f"预期结果 · {self.outcome}",
            f"兼容约束 · {self.preserve}",
            f"边界情形 · {self.boundary}",
            f"实施计划 · {self.implementation}",
        ]


PLAN = """
Define a concise testable behavior contract for the editor, not a general strategy.
Use existing inventory paths only; import_edges are [importer, dependency]. Pinned files
are included automatically. Select the defining implementation AND, if available, the most
relevant caller, sibling implementation or protocol definition. Put the best supporting
file first when the primary implementation is already pinned. Do not list unrelated files.
entry: the real public invocation and specific input from the issue, including implicit defaults.
outcome: the externally observable result for that invocation (value, format, exception or events).
preserve: one existing neighboring input and its required unchanged outcome.
boundary: a distinguishing counterexample to a superficial fix and the expected behavior.
implementation: the responsible symbol, smallest change and integration point.
Use identifiers verbatim. Keep each field short. Mark uncertain details as hypotheses rather
than inventing APIs, optional flags, requirements, or test results."""


EDIT = """
The plan is a proposed contract, not authority. Resolve any conflicts in favor of the
actual issue and original source. Validate the complete public operation: follow defaults,
dispatch and state changes through the final consumer, not just a similarly named helper.
Check the original reproduction, a counterexample and an unaffected neighbor. An opt-in
parameter or a different caller cannot fix an existing default invocation. Follow nearby
patterns for registration, error types, ordering, end conditions and whitespace. Implement
the general rule; do not special-case a literal, suppress a symptom or rewrite unrelated APIs.
Keep the output strictly to the requested proposal, using unique anchors from visible original
source. Do not quote omitted lines or use an ellipsis as a substitute for code."""


def failure_hint(edits, sources):
    """Advisory hints derived only from a rejected proposal, never from hidden tests."""
    before = "\n".join(e["before"] for e in edits)
    after = "\n".join(e["after"] for e in edits)
    hints = []
    # An unresolved name may be inherited or dynamic: advise, never reject.
    calls = set(re.findall(r"\b(?:self|cls)\.(_\w{1,64})\s*\(", after))
    visible = "\n".join(sources.values())
    if any(
        name not in visible and not re.search(r"\bdef\s+" + re.escape(name) + r"\s*\(", after)
        for name in calls
    ):
        hints.append(
            "A new private helper call has no visible definition or use. Prefer a verified API."
        )
    if before and re.sub(r"\b\w+\b", "_", before) == re.sub(r"\b\w+\b", "_", after):
        hints.append(
            "The control structure did not change. Check if renaming alone actually changes behavior."
        )
    if "def " in after or "def " in before:
        hints.append("Recheck behavior when called with the existing signature and defaults.")
    if any(s in after for s in ("except ", "warnings.", "logging.", "logger.")):
        hints.append("Avoid hiding errors or filtering messages instead of fixing the cause.")
    if any(s in after for s in ("yield ", "return ", "break", "continue")):
        hints.append("Trace all exits, empty input and the final emitted value or event.")
    if any(s in after for s in ("sorted(", ".sort(", "set(", ".items(")):
        hints.append("Respect ties, duplicates and stability, not just the set of values.")
    return " ".join(hints[:2])
