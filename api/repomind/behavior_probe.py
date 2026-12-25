"""Falsify planning assumptions using only the source already approved for editing.

No execution or import of untrusted code. A shape match is NOT a behavioral pass.
"""

from __future__ import annotations

import ast
import inspect
import re

from pydantic import BaseModel, ConfigDict, Field

from .grounded import GAP

PLAN = """
Act as a regression engineer. Use the issue and evidence snippets, not guessed tests.
Select 1-6 existing paths in priority order, including the responsible implementation;
pinned paths are already reserved. Pick only relevant collaborators.
trigger: one concrete Python call reproducing the issue, without assignment or prose.
expected: observable outcome for this call, including output type, order or exception.
control: a different nearby Python call which should retain its existing behavior.
unchanged: its observable result or invariant. Prefer a valid input threatened by this change.
witness: one short verbatim line of implementation from the supplied evidence that may
explain the failure, or an empty string when unseen. Do not invent code.
constraint: the important boundary or dispatch rule distinguishing a general fix from
a special case, e.g. the other implementation of the same operation. No reasoning trace.
Calls may use representative variable names; never invent configuration to make the bug go away."""

EDIT = """
Return a JSON object with primary and alternative. Each proposal contains a one-sentence
summary and edits [{path,before,after}]. Primary must be your best complete fix. Alternative
is a second self-contained, materially different solution against the SAME originals, or
null if there is no defensible alternative. Do not split a fix between candidates or vary
only formatting. For ambiguous semantics consider a minimal compatibility-preserving fix
versus adjusting the shared abstraction. Put the better solution first.
Reconcile the proposed probes with the actual source and issue before editing. They are
hypotheses, NOT tests. Check the caller's default path and the result actually consumed.
Fix all affected branches of that operation without changing other inputs: check parallel
implementations, directionality, multiplicity, empty values, exception types, and opt-outs
when relevant. Reuse the project's standard generator/dispatcher rather than hardcoding
example output. For unsafe transformations, prefer preserving the original representation
over approximating it. Avoid speculative APIs and unrelated cleanup.
Use 1-6 non-overlapping exact replacements in existing files. Each before must occur
exactly once and be contiguous ORIGINAL text (indentation, quotes, newlines included);
after replaces it. Use short unique anchors; include a distinctive adjacent line if needed.
Never copy a gap marker. Under 8192 UTF-8 bytes per before/after. Preserve tests.
On repair, previous_edits are rejected clues. Check what they missed. Do not repeat a
failed diff: return complete corrected edits against ORIGINAL sources only."""


class ProbePlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    paths: list[str] = Field(min_length=1, max_length=6)
    trigger: str = Field(min_length=1, max_length=130)
    expected: str = Field(min_length=1, max_length=130)
    control: str = Field(min_length=1, max_length=130)
    unchanged: str = Field(min_length=1, max_length=130)
    witness: str = Field(max_length=180)
    constraint: str = Field(min_length=1, max_length=220)

    @property
    def plan(self):
        return [
            f"修复目标 · {self.trigger} → {self.expected}",
            f"保留行为 · {self.control} → {self.unchanged}",
            f"边界条件 · {self.constraint}",
        ]


def _shape(node, call):
    """Use parameter names and presence of defaults only, never their values."""
    p = inspect.Parameter
    args = node.args
    pos = args.posonlyargs + args.args
    params = []
    for i, param in enumerate(pos):
        if not i and param.arg in ("self", "cls"):
            continue
        kind = p.POSITIONAL_ONLY if i < len(args.posonlyargs) else p.POSITIONAL_OR_KEYWORD
        default = p.empty if i < len(pos) - len(args.defaults) else None
        params.append(p(param.arg, kind, default=default))
    if args.vararg:
        params.append(p(args.vararg.arg, p.VAR_POSITIONAL))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        params.append(p(arg.arg, p.KEYWORD_ONLY, default=p.empty if default is None else None))
    if args.kwarg:
        params.append(p(args.kwarg.arg, p.VAR_KEYWORD))
    sig = inspect.Signature(params)
    try:
        bound = sig.bind(*call.args, **{kw.arg: kw.value for kw in call.keywords})
    except TypeError:
        return "shape mismatch"
    defaulted = [
        k
        for k, v in sig.parameters.items()
        if k not in bound.arguments and v.default is not p.empty
    ]
    return "shape fits" + ("; default " + ",".join(defaulted)[:48] if defaulted else "")


def shape(text, parts):
    try:
        call = ast.parse(text, mode="eval").body
        if (
            not isinstance(call, ast.Call)
            or any(isinstance(a, ast.Starred) for a in call.args)
            or any(k.arg is None for k in call.keywords)
        ):
            return "dynamic"
        name = getattr(call.func, "attr", None) or getattr(call.func, "id", None)
        if not name:
            return "dynamic"
        # Parse only the header. Windows can start/end inside another method.
        pattern = re.compile(
            r"(?m)^[ \t]*((?:async[ \t]+)?def[ \t]+" + re.escape(name) + r"[ \t]*\()"
        )
        matches = []
        for part in parts:
            for match in pattern.finditer(part):
                matches.append((part, match.start(1)))
                if len(matches) > 1:
                    return "multiple definitions; check dispatch"
        if not matches:
            return "definition not visible"
        part, offset = matches[0]
        head = part[offset : offset + 1500]
        for i, m in enumerate(re.finditer(r"\)\s*(?:->[^\n:]{1,120})?:", head)):
            if i > 8:
                break
            try:
                header = ast.parse(head[: m.end()] + " pass").body[0]
            except SyntaxError:
                continue
            if isinstance(header, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return _shape(header, call)
    except (SyntaxError, ValueError, TypeError, RecursionError, OverflowError):
        pass
    return "unknown"


def verify(plan, sources):
    parts = [part for value in sources.values() for part in value.split(GAP)]
    line = plan.witness
    count = (
        sum(1 for part in parts for row in part.splitlines() if row.strip() == line) if line else 0
    )
    status = "unique" if count == 1 else "ambiguous" if count else "not confirmed; rederive"
    trigger = shape(plan.trigger, parts)
    control = (
        shape(plan.control, parts) if plan.trigger != plan.control else "duplicate; replace control"
    )
    # Do not echo an unconfirmed line to the editor as source evidence.
    facts = [
        *plan.plan,
        f"Static check only: trigger {trigger}; control {control}. Witness {status}.",
    ]
    if count == 1:
        facts.append(f"Visible line · {line}")
    return facts
