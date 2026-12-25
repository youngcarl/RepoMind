"""Execution-informed selection. The core never runs generated code on the host."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256

from pydantic import Field

from . import behavior_probe
from .probe_rank import STATES, rank

PLAN = (
    behavior_probe.PLAN
    + """
Also write three short self-contained Python scripts to test observable behavior using
the actual installed checkout. Each script runs alone, WITHOUT pytest, with src and
the project root on sys.path. Use real project imports and public calls, deterministic
in-memory data, and finish with an explicit top-level assert. No markdown, fixture,
test modules, shell, network, environment, filesystem, dynamic evaluation or dunder access.
Each script should be 3-10 lines. No mocked replacement for the behavior under test.
reproduction: express the issue's requested result (red before, green after).
boundary: vary one input that would expose an incomplete implementation; assert the
correct general result, not the bug. For expected exceptions catch the specific type
and assert a boolean at the end. Avoid order-sensitive comparisons of unordered data.
preservation: related supported invocation with an exact result ALREADY correct prior
to editing. This is a guard against regressions. Do not reuse the same case three times."""
)

EDIT = """
Write TWO independently applicable proposals primary and alternative. Each contains a
brief summary and edits [{path,before,after}]. Both must be complete, self-contained
solutions AGAINST THE ORIGINAL, never successive changes. Do not include tests in edits.
Primary: your strongest interpretation of the requested public behavior, following the
project's established helpers, conventions and existing API, including implicit defaults.
Alternative: solve the same task by a genuinely different mechanism, integration point
or narrower compatibility guard. If the intended interface is ambiguous, cover a different
plausible interpretation in the alternative. Avoid extra flags unless required by the API.
Never vary just names, comments or formatting. Never special-case an example or a probe.
Trace dispatch, return types, all implementations of the affected operation, exact output,
invalid inputs, ordering, multiplicity, and the next consumer as relevant. Preserve unrelated
modes. Prefer existing formatters and validation helpers to handwritten substitutes.
The plan contains hypotheses and baseline signals from generated probes, NOT requirements
or grading tests. The issue and observed original source take priority. On repair use the
previous diagnostics, not the old patch as a base. If probes passed yet behavior failed,
check for missing API surface or a different intended contract, instead of tuning examples.
Each proposal: 1-6 short non-overlapping replacements in one existing implementation file.
Each before must be an EXACT UNIQUE contiguous substring of visible ORIGINAL text, including
indentation and whitespace; after must differ. No gap markers. Under 8192 UTF-8 bytes per
before and after. Keep both solutions compact enough to complete the JSON object."""


class TrialPlan(behavior_probe.ProbePlan):
    reproduction: str = Field(min_length=1, max_length=1200)
    boundary: str = Field(min_length=1, max_length=1200)
    preservation: str = Field(min_length=1, max_length=1200)


KINDS = ("reproduction", "boundary", "preservation")
_active = ContextVar("active_trial", default=None)


def policy_profile(critic):
    """Select the same prompts and executor in disclosure, inference and validation."""
    if critic:
        from . import critic_trials

        return critic_trials
    from . import policy_trials

    return policy_trials


@contextmanager
def bind(
    runner,
    trace,
    *,
    challenge=None,
    contract=None,
    judge=None,
    policy=None,
    critic=None,
    critic_budget=None,
):
    """Only callers explicitly supplying an isolated runner may enable the route."""
    if not callable(runner) or trace:
        raise ValueError("expected a fresh isolated trial")
    if critic is not None:
        session = policy_profile(True).Session(
            runner, trace, challenge, contract, judge, policy, critic, critic_budget
        )
    elif policy is not None:
        session = policy_profile(False).Session(runner, trace, challenge, contract, judge, policy)
    elif judge is not None:
        from . import judged_trials

        session = judged_trials.Session(runner, trace, challenge, contract, judge)
    elif contract is not None:
        from . import contract_trials

        session = contract_trials.Session(runner, trace, challenge, contract)
    elif challenge is not None:
        from . import challenges

        session = challenges.Session(runner, trace, challenge)
    else:
        session = Session(runner, trace)
    token = _active.set(session)
    try:
        yield
    finally:
        _active.reset(token)


def current():
    return _active.get()


class Session:
    def __init__(self, runner, trace):
        self.runner = runner
        self.trace = trace
        self.tests = ()

    def _run(self, files, diff):
        try:
            result = self.runner(files, diff, self.tests)
            if (
                isinstance(result, tuple)
                and len(result) == 3
                and all(type(s) is str and s in STATES for s in result)
            ):
                return list(result)
        except Exception:
            # No runner message, user code, traceback or project output crosses this boundary.
            pass
        return ["error"] * 3

    def calibrate(self, plan):
        if self.tests:
            raise ValueError("probes are immutable")
        self.tests = tuple(getattr(plan, k) for k in KINDS)
        base = self._run({}, None)
        self.trace.update(tests=list(self.tests), baseline=base, rounds=[])
        return (
            "Generated probes on original only (not grading): "
            + ", ".join(f"{k}={s}" for k, s in zip(KINDS, base, strict=True))
            + ". Invalid or missing checks prove nothing."
        )

    def choose(self, files, diffs, rows, static):
        if not self.tests:
            raise ValueError("missing baseline")
        valid = [i for i, r in enumerate(rows) if r["state"] == "viable"]
        results = [None] * len(rows)
        if valid:
            with ThreadPoolExecutor(max_workers=len(valid), thread_name_prefix="probe") as pool:
                futures = {i: pool.submit(self._run, files, diffs[i]) for i in valid}
                for i, future in futures.items():
                    results[i] = future.result()
        selected = rank(self.trace["baseline"], results, static)
        self.trace["rounds"].append(
            dict(
                hashes=[sha256(d.encode()).hexdigest() if d else None for d in diffs],
                static=static,
                selected=selected,
                results=results,
            )
        )
        return selected

    def hint(self):
        if not self.trace.get("rounds"):
            return ""
        last = self.trace["rounds"][-1]
        selected = last["results"][last["selected"]]
        if selected is None:
            return ""
        return (
            " Generated probes (not upstream): "
            + ", ".join(
                f"{k} {before}->{after}"
                for k, before, after in zip(KINDS, self.trace["baseline"], selected, strict=True)
            )
            + "."
        )
