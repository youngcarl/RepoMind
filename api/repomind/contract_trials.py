"""v9: sealed transfer and compatibility tests with contract-specific repair."""

from hashlib import sha256

from pydantic import Field

from . import challenges, contract_rules, indexer

PLAN = (
    challenges.PLAN.replace("ONLY three", "ONLY five")
    + """
The bug report gives observations and possibly a guess at a solution. Do not encode
that guess as an oracle. Look for examples and documented invariants in real source.
Use direct project imports, not test helpers. A changed output must be compared to
an independently derived value, not to itself or a hardcoded implementation detail.
Make all five scripts SHORT (under 700 characters each ideally), executable and standalone.
No prose, no comments, no path setup. Every script must contain an explicit import,
an actual invocation, and a top-level assert on a computed result. Avoid broad exception
handling, permissive alternatives, truthiness-only checks, stripping, lowercasing or
sorting results. Prefer exact public outputs including empty, negative and nested cases.
transfer: Attempt to DISPROVE your reproduction's assumptions. Exercise the real next
consumer, another entry point, a composed operation or a reverse conversion. A patch
fixing only the report's example should fail this. Vary the observation, not just data.
If a capability is ambiguous, use a supported peer as the specification, not guesswork.
compatibility: a different, adjacent public operation or mode that currently works
and could be broken by the straightforward fix. Verify the negative case too when
possible. Favor a precise sentinel, exception class, call order, byte-for-byte output,
or state after a second invocation. This must pass on the untouched project.
"""
)

EDIT = (
    challenges.EDIT
    + """
Treat the issue as evidence, not a design spec. Disambiguate implicit requirements
from *this version's* callers, peer implementations and docstrings. First identify the
public contract which a maintainer would add to existing tests, not only the sample.
When a report proposes a behavior, ask whether peer APIs support that behavior or
deliberately reject it. Resolve preserve vs delete vs recompute from postconditions.
Trace both the caller and the next consumer, forward and reverse transformations.
For new capabilities implement the idiomatic public surface, not just an internal helper.
For bug fixes follow project naming/error/format conventions, preserve legacy modes,
and avoid broad unrelated refactors. Include the complete minimal change in primary.
Use alternative to challenge the key assumption in primary. Never edit a reference
module just to change how a problem is observed. On repair favor the missing behavior
over rewriting the previous algorithm in different words. Do not return previous edits.
"""
)

ADVICE = {
    "anchor": "Use the smallest unique complete lines, exactly as displayed. Never anchor on an earlier proposal.",
    "preserve": "Restore the default path and unrelated cases first. Make opt-in behavior match existing options and call sites, including negative inputs.",
    "consumer": "A downstream or composed operation is inconsistent. Follow the intermediate representation from producer to consumer and back. Prefer a shared invariant to a formatting workaround.",
    "shared_assumption": "Both independently proposed variants satisfied the generated examples yet the actual request failed. Reject their COMMON premise. Derive a different public contract from a peer API; check support vs explicit rejection, result type vs side effect, and default vs explicit modes. Give two materially distinct corrections.",
    "missing_requirement": "Local examples are too narrow. Audit a distinct caller, sibling mode and exact output. Correct a missed entry point or implicit requirement, not a cosmetic difference.",
    "reconstruct": "Trace the first broken public postcondition and compare to a known working sibling, including error handling and external consumers.",
}


class ContractSuite(challenges.ChallengeSuite):
    transfer: str = Field(min_length=1, max_length=1200)
    compatibility: str = Field(min_length=1, max_length=1200)


def describe(prompt, bridges):
    steps = [contract_rules.FACETS[f][1] for f in contract_rules.facets(prompt)]
    if bridges:
        steps.append(
            "Inspect the related source windows for consumers, defaults and peer behavior. Distinguish coincidental name matches from actual dependencies."
        )
    return steps


class Session(challenges.Session):
    def __init__(self, runner, trace, challenge, contract):
        super().__init__(runner, trace, challenge)
        if type(contract) is not dict or contract:
            raise ValueError("fresh contract required")
        self.contract = contract

    def calibrate(self, suite, prompt, *, bridges=()):
        if not isinstance(suite, ContractSuite) or self.tests:
            raise ValueError("expected a fresh contract suite")
        original = [suite.reproduction, suite.boundary, suite.preservation]
        extras = [suite.transfer, suite.compatibility]
        seen = set()
        programs = []
        for i, script in enumerate(original + extras):
            shape = contract_rules.fingerprint(script)
            # Preserve the original three measurement channels. Reject a
            # degenerate or literal-only repeat on the added transfer channel.
            programs.append(script if i < 3 or (shape and shape not in seen) else "")
            if shape:
                seen.add(shape)
        self.prompt = prompt
        self.tests = tuple(programs)
        base, control = self._execute({}, None)
        self.trace.update(tests=original, baseline=base[:3], rounds=[])
        self.challenge.update(control=control, rounds=[], strategy=None, category=None)
        self.contract.update(
            bridges=list(bridges),
            facets=contract_rules.facets(prompt),
            baseline=base[3:],
            probes=[
                dict(
                    sha256=sha256(script.encode()).hexdigest(),
                    source=None if indexer.is_sensitive(script) else script,
                )
                for script in extras
            ],
            rounds=[],
            strategy=None,
        )

    def rank(self, results, delta, static, prior):
        # Split public traces to retain a directly comparable 3-test metric.
        extra = [s[3:] if s else None for s in results]
        for i, s in enumerate(results):
            if s:
                results[i] = s[:3]
        winner = contract_rules.contract_rank(
            self.trace["baseline"], results, static, delta, self.contract["baseline"], extra
        )
        self.contract["rounds"].append(dict(results=extra, prior=prior, selected=winner))
        return winner

    def repair(self, category):
        super().repair(category)
        strategy = contract_rules.escalation(category, self.trace, self.contract)
        self.contract["strategy"] = strategy
        guidance = ADVICE[strategy]
        if category == "independent":
            guidance += " " + contract_rules.FACETS[self.contract["facets"][0]][1]
        return guidance
