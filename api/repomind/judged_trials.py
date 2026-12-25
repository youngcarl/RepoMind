"""Source-grounded tests and blind, deterministic adjudication, isolated from grading."""

import re
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from pydantic import Field

from . import contract_rules, contract_trials, indexer, test_judge
from .probe_rank import STATES

PLAN = """
You write a compact executable specification for the checked-out version, BEFORE any patch.
Evidence records tagged example, contract, guard or consumer are verbatim original code.
Use them as the basis of assertions. An issue author's proposed implementation is not an
oracle. Never derive expectations from a proposed fix, copy a bug into a regression test,
or assume a particular pretty-printing style without source evidence. Test the public
contract at the correct level. For ambiguous behavior prefer a real working counterpart,
a public round trip, or a metamorphic invariant over guessing a string. Distinguish
unsupported inputs from requests to add support. Check what the caller actually observes.

Return exactly SEVEN tiny self-contained Python programs, independent and deterministic.
Each runs in a fresh interpreter with repository and src already on the import path.
Each must import a real project API, invoke it, and end with a nontrivial top-level assert
on the computed result. No prose, comments, markdown, star imports, mocks, test helpers,
shell, dunders, reflection, filesystem, network or path setup. No sys, os, pytest,
unittest, importlib, inspect, getattr, open, exec, eval, globals or broad exception catches.
Use in-memory data. Keep each 3-9 lines, ideally 250-500 characters. Avoid clocks, random
values, lossy normalization, order assumptions on unordered values, tautologies and
truthiness-only asserts. Catch specific expected exceptions using a flag when necessary.
Do not repeat the same check with just a different literal.
reproduction: smallest direct symptom. Assert the externally required fix.
boundary: test non-expansion. Construct a near-miss where an eager fix would change
working behavior. Preserve exact public representation for a semantically different
case that shares the syntax. Exercise a real API option or outer wrapper, not a helper.
preservation: an already working control verified from source. Assign its observable
result to observed and assert an exact known value, not the broken behavior.
transfer: test the actual external contract, not an internal intermediate. Prefer
the exact public output bytes, trailing separators, original ordering, exception type,
or full result object following a related example. When configurable, exercise the
explicit option by its conventional keyword and a non-default value.
compatibility: a documented example or neighboring operation that should work today.
rival: take a DIFFERENT maintainer's position. Assume the requester's suggested behavior
is WRONG and find the strongest defensible alternative policy implied by existing code.
Do NOT repeat reproduction's desired output, do not negate it mechanically either.
For unsupported input assert explicit documented rejection via a specific exception,
rather than successfully returning some answer. For lossy translations check the
conservative fallback or unsupported marker. For ambiguous formatting assert the
alternative canonical spelling, full whitespace or ordering used by peers. For a new
capability exercise a conventional opt-in argument with the previous default intact.
For a crash consider narrowing the admissible domain instead of silently coercing.
Pick ONE plausible competing behavior; this is a hypothesis, not a guaranteed oracle.
legacy: exercise a small table of 3-5 distinct nearby negative controls: similar but\nNOT requested inputs, mixed forms and defaults most likely broken by an overbroad fix. Store the precise public output in observed. We will record and
compare its original value automatically: assert a meaningful invariant, don't guess
a literal output. For both observed variables use small JSON scalars, lists or string-key
dictionaries with all meaningful fields; no object identities or unstable reprs.
"""

EDIT = (
    contract_trials.EDIT
    + """
Before writing either patch, look for a working peer and trace the effect through
all public wrappers. Resolve disagreements between a suggested implementation and
the repository's demonstrated conventions in favor of the latter. Check whether
a maintainer would reject that input, preserve the legacy default, or require a
new public option. Prefer the smallest policy the maintainer can safely adopt. Avoid\nadding semantics for additional inputs merely because they are related. When a class\nof inputs is unsupported elsewhere, consider explicit rejection rather than inventing\nsupport. Respect conventions for exact public strings and keyword names. Check a full second pass for idempotence, exceptions, whitespace,
mixed input forms, metadata and side effects where relevant. Do not make both
proposals depend on the same unverified assumption. Avoid speculative large rewrites.
"""
)


class JudgeSuite(contract_trials.ContractSuite):
    rival: str = Field(min_length=1, max_length=1200)
    legacy: str = Field(min_length=1, max_length=1200)


def programs(sources):
    """Keep the five legacy channels comparable; suppress duplicates in the new ones."""
    seen = set()
    out = []
    for i, script in enumerate(sources):
        shape = contract_rules.fingerprint(script) if script else None
        out.append((script or "") if i < 3 or (shape and shape not in seen) else "")
        if shape:
            seen.add(shape)
    return tuple(out)


def public(source):
    return dict(
        sha256=sha256(source.encode()).hexdigest(),
        source=None if indexer.is_sensitive(source) else source,
    )


def run_checks(runner, files, diff, tests):
    try:
        states, digests = runner(files, diff, tests)
        if (
            type(states) is not tuple
            or len(states) != 7
            or not all(type(s) is str and s in STATES for s in states)
        ):
            raise ValueError
        if type(digests) is not tuple or len(digests) != 2:
            raise ValueError
        controls = [
            v
            if states[i] == "pass" and type(v) is str and re.fullmatch("[a-f0-9]{64}", v)
            else None
            for v, i in zip(digests, (2, 6), strict=True)
        ]
        return list(states), *controls
    except Exception:
        return ["error"] * 7, None, None


class Session(contract_trials.Session):
    def __init__(self, runner, trace, challenge, contract, judge):
        super().__init__(runner, trace, challenge, contract)
        if type(judge) is not dict or judge:
            raise ValueError("expected fresh judge")
        self.judge = judge

    def calibrate(self, suite, prompt, *, bridges=(), evidence=()):
        if not isinstance(suite, JudgeSuite) or self.tests:
            raise ValueError("expected one sealed judge suite")
        original = [suite.reproduction, suite.boundary, suite.preservation]
        extra = [suite.transfer, suite.compatibility, suite.rival, suite.legacy]
        sources = original + extra
        self.prompt = prompt
        self.tests = programs(sources)
        # No candidate, reference, grading test or model self-rating enters the judge.
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="calibration") as pool:
            runs = [pool.submit(run_checks, self.runner, {}, None, self.tests) for _ in range(2)]
            base, control, snapshot = runs[0].result()
            again, control2, snapshot2 = runs[1].result()
        if control != control2:
            control = None
            if again[2] == "pass":
                again[2] = "invalid"
        if snapshot is None or snapshot != snapshot2:
            snapshot = None
            if again[6] == "pass":
                again[6] = "invalid"
        receipts = test_judge.receipts([e for e in evidence if e.get("kind") in test_judge.KINDS])
        safe = [public(s) for s in sources]
        weights = test_judge.scores([p["source"] for p in safe], base, again, receipts)
        self.trace.update(tests=original, baseline=base[:3], rounds=[])
        self.challenge.update(control=control, rounds=[], strategy=None, category=None)
        self.contract.update(
            bridges=list(bridges),
            facets=contract_rules.facets(prompt),
            baseline=base[3:5],
            probes=safe[3:5],
            rounds=[],
            strategy=None,
        )
        self.judge.update(
            evidence=receipts,
            probes=safe[5:],
            baseline=base[5:],
            repeat=again,
            scores=weights,
            snapshot=snapshot,
            rounds=[],
        )

    def _execute(self, files, diff):
        states, control, last = run_checks(self.runner, files, diff, self.tests)
        return test_judge.snapshot_assertion(states, last, self.judge["snapshot"]), control

    def rank(self, results, delta, static, prior):
        old = [s[:5] if s else None for s in results]
        previous = super().rank(old, delta, static, prior)
        baseline = self.trace["baseline"] + self.contract["baseline"] + self.judge["baseline"]
        chosen = test_judge.decide(results, self.judge["scores"], baseline, previous)
        self.contract["rounds"][-1]["selected"] = chosen
        self.judge["rounds"].append(
            dict(results=[s[5:] if s else None for s in results], prior=previous, selected=chosen)
        )
        results[:] = old
        return chosen

    def repair(self, category):
        advice = super().repair(category)
        if category != "independent":
            return advice
        final = self.judge["rounds"][0]
        chosen = final["results"][final["selected"]]
        if chosen:
            if chosen[1] in ("assertion", "exception") and self.judge["scores"][6] >= 60:
                return (
                    "An established adjacent call changed. Restore its original behavior first. "
                    + advice
                )
            if chosen[0] in ("assertion", "exception") and self.judge["scores"][5] >= 60:
                return (
                    "A competing-contract check failed. Revisit support vs rejection and the public interface. "
                    + advice
                )
        return (
            "Do not rely on passing self-tests. Infer the omitted contract from a caller or documented example. "
            + advice
        )
