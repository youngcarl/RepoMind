"""Blind ten-channel trials with paired contract probes and calibrated voting."""

import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import Field

from . import contract_rules, policy_rank, test_judge
from . import judged_trials as previous
from .probe_rank import STATES

PLAN = """
You are an adversarial upstream maintainer, separate from the patch author. Before
editing, design a compact contract suite. A plausible but wrong implementation often
solves the issue literally and passes all direct examples. Spend most of your effort
on what that seemingly correct implementation would get WRONG. The issue author's
proposed implementation is not an oracle. Respect the checked-out version. Tagged
examples, guards, consumer and contract snippets are exact source evidence.

Write exactly ten tiny standalone Python programs, 3-8 lines each. They run in
separate interpreters with the repository and src on sys.path. Each must import
the real package, invoke project code and end with a meaningful top-level assert on
its actual result. Use only in-memory inputs. No prose, dunders, reflection, filesystem,
network, shell, sys, os, importlib, getattr, open, pytest, test helpers, unittest, star
imports, random inputs, bare except or except Exception. Use specific exception types
and a flag asserted after try for error contracts. Prefer 200-460 characters each.
Never assert an accidental ordering, normalize away information or compare an expression
to itself. Use small deterministic JSON values for observed, no object identities.

Before answering, distinguish the minimal accepted policy from a seductive over-fix.
Find multiple real discriminators. Use different inputs and genuinely independent
oracles. A maintainer might reject invalid input rather than fabricate a result.
A maintainer might preserve an awkward default, require explicit opt-in, keep the
existing output type, treat malformed and empty differently, prefer a canonical
representation or reserve a public keyword. Look for what similar public APIs do.
NEVER assume every mode should acquire the new behavior.

reproduction: reproduce the smallest public symptom. Test the essential postcondition
only, not presentation details or a guessed implementation.
boundary: seek an exception to the generalization in the issue. Test that a related
but excluded construct keeps the old behavior. Use an exact peer as oracle.
preservation: a documented unaffected working invocation with exact known output.
Assign its public result to observed and check that result.
transfer: follow one case to a downstream consumer. Assert only what MUST hold across
plausible fixes. If unsupported input, take the caller's expected exception path seriously.
compatibility: a genuinely unrelated existing control using an example from source.
rival: take the opposite maintainer position from the report. Assert one SPECIFIC
well-motivated competing contract: documented rejection, canonical spelling, or
a conservative default. For unsupported input test rejection via a specific exception
rather than successful conversion. For new options exercise opt-in with defaults intact.
Do not mechanically negate the first assert. Do not invent unsupported APIs.
legacy: test several nearby stable calls most vulnerable to collateral changes.
Store their exact outputs together in observed; we compare the untouched checkout's
value automatically. Use a stable invariant; do not guess a string literal here.
limit_case: find a subtle case where a human maintainer would intentionally NOT
apply all of the issue's recommended transformation. Exercise an omitted parameter,
mixed tokens, duplicate or similarly named input; check its exact contract.
alternate: test another credible resolution DIFFERENT from rival and reproduction.
Prioritize public representation at the consumer: use exact emitted bytes including
trailing separators, precise type, exception class, ordering, name or mutation target.
Use the repo's prevailing convention, not the issue's preferred output. Where multiple
forms are valid, exercise an alternative canonical input and assert the exact normalization.
roundtrip: challenge overreach with a second operation that should remain valid,
an inverse, a second pass, or equivalence with a supported sibling. Check a single
discriminating observable invariant. Use non-default parameters or more than one
element. No reproduction-only input, speculative formatting or implementation details.
"""

EDIT = (
    previous.EDIT
    + """
For the primary fix infer the smallest maintainer-acceptable policy. Ground it in an
existing caller or peer. Make the second proposal cover a genuinely DIFFERENT plausible
contract where the issue is underspecified, not a syntactic rewrite of the same idea.
If the behavior is unambiguous, use an independent implementation instead. Consider
both exact public behavior and what must remain unchanged. Do not invent APIs just to
offer two variants. Verify that every referenced name exists at module import time in
THIS version. Check aliases, in-place operation, mixed cases, repeated application,
default vs explicit flags and metadata. Preserve existing ordering and exception type.
After a rejected attempt, do not double down on its assumptions: revisit whether the
correct behavior is explicit rejection, canonical conversion, or compatibility.
"""
)


class PolicySuite(previous.JudgeSuite):
    limit_case: str = Field(min_length=1, max_length=1200)
    alternate: str = Field(min_length=1, max_length=1200)
    roundtrip: str = Field(min_length=1, max_length=1200)


def run_checks(runner, files, diff, tests):
    try:
        states, digests = runner(files, diff, tests)
        if (
            type(states) is not tuple
            or len(states) != 10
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
        return ["error"] * 10, None, None


class Session(previous.Session):
    def __init__(self, runner, trace, challenge, contract, judge, policy):
        super().__init__(runner, trace, challenge, contract, judge)
        if type(policy) is not dict or policy:
            raise ValueError("expected empty policy")
        self.policy = policy

    def calibrate(self, suite, prompt, *, bridges=(), evidence=()):
        if not isinstance(suite, PolicySuite) or self.tests:
            raise ValueError("expected fresh policy suite")
        sources = [getattr(suite, k) for k in PolicySuite.model_fields]
        self.tests = previous.programs(sources)
        self.prompt = prompt
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="policy") as pool:
            jobs = [pool.submit(run_checks, self.runner, {}, None, self.tests) for _ in range(2)]
            base, control, snapshot = jobs[0].result()
            again, second, last = jobs[1].result()
        if control != second:
            control = None
            if again[2] == "pass":
                again[2] = "invalid"
        if snapshot is None or snapshot != last:
            snapshot = None
            if again[6] == "pass":
                again[6] = "invalid"
        receipts = test_judge.receipts([e for e in evidence if e.get("kind") in test_judge.KINDS])
        safe = [previous.public(s) for s in sources]
        clean = [p["source"] for p in safe]
        self.trace.update(tests=sources[:3], baseline=base[:3], rounds=[])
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
            probes=safe[5:7],
            baseline=base[5:7],
            repeat=again[:7],
            scores=test_judge.scores(clean[:7], base[:7], again[:7], receipts),
            snapshot=snapshot,
            rounds=[],
        )
        self.policy.update(
            probes=safe[7:],
            baseline=base[7:],
            repeat=again[7:],
            weights=policy_rank.weights(clean, base, again, receipts),
            rounds=[],
        )

    def _execute(self, files, diff):
        states, control, last = run_checks(self.runner, files, diff, self.tests)
        return test_judge.snapshot_assertion(states, last, self.judge["snapshot"]), control

    def rank(self, results, delta, static, prior):
        shorter = [s[:7] if s else None for s in results]
        old = super().rank(shorter, delta, static, prior)
        base = (
            self.trace["baseline"]
            + self.contract["baseline"]
            + self.judge["baseline"]
            + self.policy["baseline"]
        )
        chosen, reason = policy_rank.decide(
            results, self.policy["weights"], base, static, old, delta
        )
        self.contract["rounds"][-1]["selected"] = chosen
        self.judge["rounds"][-1]["selected"] = chosen
        self.policy["rounds"].append(
            dict(
                results=[s[7:] if s else None for s in results],
                prior=old,
                selected=chosen,
                reason=reason,
            )
        )
        results[:] = shorter
        return chosen

    def repair(self, category):
        advice = super().repair(category)
        if category != "independent":
            return advice
        p = self.policy["rounds"][0]
        i = p["selected"]
        rows = [
            part["rounds"][0]["results"][i]
            for part in (self.trace, self.contract, self.judge, self.policy)
        ]
        if all(rows):
            signals = sum(rows, [])
            if signals.count("exception") >= 7:
                return (
                    "Check module initialization, version-local constants and constructor signatures before reasoning about output. "
                    + advice
                )
            if p["reason"] in ("rival", "conflict") or any(
                signals[j] in ("assertion", "exception") for j in (5, 8)
            ):
                return (
                    "The intended policy is disputed. Do not optimize for one generated example. Use one proposal for a stricter competing requirement and check the original API surface. "
                    + advice
                )
            if signals[9] == "assertion":
                return (
                    "Check the first information lost when composing operations, repeating the call or converting back. "
                    + advice
                )
        return advice
