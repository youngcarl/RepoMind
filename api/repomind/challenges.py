"""Independent, sealed test author and outcome-only feedback for a blind patcher."""

import re
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field

from . import behavior_mutants, probe_rank

PLAN = """
You are the independent test author, not the implementer. No patch is available.
Return ONLY three executable Python scripts. Derive oracles from public behavior,
not from how you think a patch would work. Each script runs alone in a clean Python
process with the original project and src already on the import path. Use actual
project imports and public calls with deterministic in-memory inputs. 3-12 lines each,
no markdown, mocks, filesystem, shell, network, introspection, dunders, test modules,
fixtures or dynamic evaluation. No sys, os, importlib, pytest, unittest, getattr, open
or star imports. Include a top-level assert involving a computed result in each script.
Catch only the specific expected exception and assert a flag if testing rejection.
reproduction: smallest observable wrong result in the issue; red before, green after.
boundary: generate a novel counterexample that defeats an obvious incomplete solution.
Vary a second mode, consumer, or nested input. Check a pair or a metamorphic relation
such as round trip, idempotence, or order preservation only if justified. Use an
independent expected result. Do not normalize away whitespace, duplicates or types.
preservation: similar, supported invocation already working in the original. Assign
its actual observable output to the variable observed BEFORE asserting it. Use only
small JSON values (str, bool, int, finite float, null, list, dict with string keys);
project objects can be projected into a list of precise public properties. No ids,
unordered iteration, clocks or random values. Assert the expected stable behavior.
"""

STEPS = (
    "Trace the public request through the owning implementation and its consumer.",
    "Resolve ambiguities with existing conventions, preserving behavior outside the request.",
)

EDIT = """
You are a patch author working independently of a test author. Infer the complete
public contract from the issue and original source. Do not invent test requirements.
Work backwards from the caller's exact expected result: method name, return vs mutation,
error behavior, whitespace, ordering, multiplicity, defaults and sibling modes.
Consider both a minimal reproduction and a distinct counterexample to a naive fix.
Check which layer actually owns the decision, all paths reaching it, and whether
the caller needs any new public entry point. Prefer existing helpers, not new flags
or speculative aliases. Match project conventions even when the issue is terse.
Return two independent complete solutions primary and alternative, each with summary
and edits [{path,before,after}]. Primary: the best idiomatic fix. Alternative: address a
different plausible interpretation, integration point or compatibility guard, not
renaming or formatting. Never hardcode examples. On repair discard assumptions refuted
by verification. Neither solution builds on the other or on previous_edits.
Each solution changes one existing implementation file, no tests, 1-6 nonoverlapping
replacements against ORIGINAL visible source. Use exact unique contiguous anchors with
literal spacing and indentation, no elisions. Each before/after under 8192 UTF-8 bytes.
"""

ADVICE = {
    "reanchor": "Rebuild unique short anchors from complete original lines. Check indentation, parse and overlap.",
    "scope": "Keep only the owning implementation file; remove ancillary changes.",
    "narrow": "Isolate the changed input class. Restore the old path for all unrelated modes; check type, ordering and exact formatting.",
    "trace": "Trace a concrete failing input from public entry to output. Correct the first divergence, not its downstream symptom.",
    "boundary": "A second input exposes an incomplete rule. Generalize across variants, nested calls, empty inputs and boundaries.",
    "blind_spot": "A code mutation escaped the checks. Look for an unexercised branch, missing public hook or implicit default. Replace the earlier assumption.",
    "reinterpret": "Generated examples passed but the issue remains. Reconsider the API contract from scratch: support vs reject, alternate callers, signature, exceptions, and exact output. Use a materially different approach.",
    "contract": "Reconstruct the contract from sibling operations and dispatch. Check every related path and prefer stable established helpers.",
}


class ChallengeSuite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reproduction: str = Field(min_length=1, max_length=1200)
    boundary: str = Field(min_length=1, max_length=1200)
    preservation: str = Field(min_length=1, max_length=1200)


def _digest(diff):
    return sha256(diff.encode()).hexdigest() if diff else None


class Session:
    def __init__(self, runner, trace, challenge):
        if not isinstance(challenge, dict) or challenge:
            raise ValueError("expected fresh challenge record")
        self.runner, self.trace, self.challenge = runner, trace, challenge
        self.tests = ()

    def _execute(self, files, diff):
        try:
            states, observed = self.runner(files, diff, self.tests)
            if (
                type(states) is tuple
                and len(states) == len(self.tests)
                and all(type(s) is str and s in probe_rank.STATES for s in states)
            ):
                if states[2] != "pass" or not (
                    type(observed) is str and re.fullmatch("[a-f0-9]{64}", observed)
                ):
                    observed = None
                return list(states), observed
        except Exception:
            pass  # quarantine runner failures and untrusted output
        return ["error"] * len(self.tests), None

    def calibrate(self, suite, prompt):
        if self.tests or not isinstance(suite, ChallengeSuite):
            raise ValueError("expected one independent suite")
        self.tests = suite.reproduction, suite.boundary, suite.preservation
        self.prompt = prompt
        base, control = self._execute({}, None)
        self.trace.update(tests=list(self.tests), baseline=base, rounds=[])
        self.challenge.update(control=control, rounds=[], strategy=None, category=None)

    def rank(self, results, delta, static, prior):
        return prior

    def choose(self, files, diffs, rows, static, *, sources, proposals):
        if not self.tests or len(rows) != 2:
            raise ValueError("missing independent tests or paired candidates")
        results, observed = [None, None], [None, None]
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="challenge") as pool:
            jobs = {
                i: pool.submit(self._execute, files, diffs[i])
                for i, row in enumerate(rows)
                if row["state"] == "viable"
            }
            for i, job in jobs.items():
                results[i], observed[i] = job.result()
        delta = [probe_rank.differential(self.challenge["control"], h) for h in observed]
        first_three = [s[:3] if s else None for s in results]
        prior = probe_rank.challenge_rank(self.trace["baseline"], first_three, static, delta)
        winner = self.rank(results, delta, static, prior)
        hashes = [_digest(d) for d in diffs]
        mutant = None
        # A mutant can challenge our tests, but can never be selected or graded.
        if not self.trace["rounds"] and results[winner] and "pass" in results[winner]:
            edited = [e.model_dump() for e in proposals[winner].edits]
            change = behavior_mutants.mutate(files, sources, self.prompt, edits=edited)
            if change and _digest(change[1]) not in hashes:
                kind, diff = change
                verdicts, _ = self._execute(files, diff)
                verdicts = verdicts[:3]  # v8 mutation metric uses only the matched trio
                mutant = dict(
                    kind=kind,
                    hash=_digest(diff),
                    results=verdicts,
                    outcome=probe_rank.mutation_outcome(results[winner], verdicts),
                )
        self.trace["rounds"].append(
            dict(hashes=hashes, static=static, selected=winner, results=results)
        )
        self.challenge["rounds"].append(dict(observed=observed, differential=delta, mutant=mutant))
        return winner

    def repair(self, category):
        strategy = probe_rank.repair_strategy(category, self.trace, self.challenge)
        self.challenge.update(strategy=strategy, category=category)
        return ADVICE[strategy]
