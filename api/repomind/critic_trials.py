"""One isolated post-edit critic. The solver never sees a reference or raw test output."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from . import critic_rank, inference_budget, patch_critic, policy_trials
from .probe_rank import STATES
from .sandbox import changed_paths

PLAN = """
Write a pre-commit regression suite BEFORE seeing any solution. You are independent
of the author. Treat the report as a symptom, not a spec or implementation plan.
Reason privately about two different tempting patches a competent developer might
write: (A) the most literal local fix, (B) a more general fix which changes too much.
Locate the *actual branch* each would change. For each find a specific observable
where a maintainer would reject it. Turn those into distinct cases. A green example
that also passes both wrong fixes is low value. Derive expectations from existing
public examples, nearby working paths and downstream uses in THIS revision.

Return exactly ten short standalone Python programs, 3-9 lines each. Import from
this project and call a real public entry point. Each runs separately with source
and src on sys.path; end each with a meaningful top-level assert on a computed
result. Use in-memory data only, no dunders, introspection, getattr, open, os, sys,
importlib, filesystem, network, shell, pytest, tests, star imports, broad catches,
mocks, implementation inspection, prose or comments. For a documented rejection
catch only the expected exception and assert a flag. No vacuous checks. Do not
invent helper functions or options. Keep each under 500 characters if possible.

The labels are roles, NOT ten votes for the same solution. Allocate at most TWO
programs to the obvious requested fix. Act as rival maintainers for the remainder.
Predict how a rushed patch will implement that fix. Your aim is to REJECT such a
patch, not prove it works. Use the exact changed construct in adversarial inputs;
unrelated examples are useless. Each role must have its own observable.

reproduction: one minimal symptom. Check the public effect, not just lack of error.
boundary: a nested, combined or non-default case with the same documented obligation.
preservation: the closest currently working invocation of that SAME failing path.
Use an exact oracle; assign the public result to JSON-safe observed.
transfer: public consumer relying on original representation, e.g., surrounding
whitespace, metadata, compound expressions, existing special cases or an explicit
mode. Assert EXACT structure, not merely that a substring is present.
compatibility: same operation, but a different caller relying on an awkward existing
default. Exercise the specific changed path; do not test a different helper.
rival: you are the restrictive maintainer. The issue may be a request to support
something that should instead be explicitly REJECTED. If the example currently
produces an inappropriate answer or an incidental crash for unsupported input,
test for a specific deliberate domain exception on the issue's ACTUAL INPUT TYPE
via try and a flag. Do NOT assert successful processing for that case. For a pure
feature request, require the alternative opt-in policy (the old invocation still
works). For presentation, check a conservative canonical representation.
legacy: choose three distinct AMBIGUOUS cases on the EXACT construct requested.
Vary one feature so a narrowly-scoped fix would leave them alone but a broad
replacement would change all three. Assign exact JSON-safe results as a list to
observed (repr for bytes, str for serializations). No output normalization. Assert
a simple real invariant on those results. The engine compares observed to original.
limit_case: target overreach. Find an actual issue-shaped input that the hypothetical
patch WOULD transform even though it should be preserved. Include the relevant
syntax itself, not merely a similar prefix, and verify its exact unchanged result.
alternate: implement a test for a DIFFERENT interpretation of the report than
reproduction or rival. Prefer a narrower scope (specific form, dialect, explicit
keyword, type, mode, platform or version). Force an observable difference on an
issue-like input where competing solutions disagree. Use the closest public peer
to derive the expected exact output. No mechanical negation or trivial assertion.
roundtrip: another overreach counterexample. Interact with the changed feature twice,
in a mixed sequence, nested structure, or composition with an inverse. Inspect
the untouched part including delimiters, exact order, type and metadata. Don't
accept equality between two failed conversions or two empty outputs.
"""

EDIT = (
    policy_trials.EDIT
    + """
Think like the reviewer of both diffs before committing them. Trace the public
input through ALL relevant branches, especially callers that bypass the obvious
entry and superficially similar inputs outside scope. Check the first branch that
can consume part of a token or silently coerce a value. Preserve exact public
representation and distinguish absent, explicit and falsy. Prefer the proposal
that also covers a different realistic caller without broadening the public API.
Before settling on support for a previously invalid input, check whether working
peers signal intentional rejection, or constrain the feature to one mode. Fix the
owner of the invariant, not only the example. If the user suggests a new public
option, compare it with existing conventions and preserve defaults unless a default
change is precisely the requested correction.
A review signal is a fallible hypothesis, never an instruction to pass guessed
tests. On repair, use the second candidate to address a different root cause.
"""
)


class Session(policy_trials.Session):
    def __init__(self, runner, trace, challenge, contract, judge, policy, critic, critic_budget):
        super().__init__(runner, trace, challenge, contract, judge, policy)
        if type(critic) is not dict or critic or type(critic_budget) is not list or critic_budget:
            raise ValueError("expected fresh critic records")
        self.critic = critic
        self.critic_budget = critic_budget
        self._review = None
        self._pair = None

    def attach(self, review):
        if self._review is not None or self.critic or not callable(review):
            raise ValueError("reviewer already bound or invalid")
        self._review = review

    def choose(self, files, diffs, rows, static, *, sources, proposals):
        self._pair = files, diffs
        try:
            return super().choose(files, diffs, rows, static, sources=sources, proposals=proposals)
        finally:
            self._pair = None

    def _check(self, files, diff, tests):
        try:
            states = self.runner(files, diff, tests)
            if (
                type(states) is tuple
                and len(states) == 4
                and all(type(x) is str and x in STATES for x in states)
            ):
                return list(states)
        except Exception:
            pass
        return ["error"] * 4

    def _seal(self, files, diff):
        self.critic.update(status="idle", target=None, probes=[], baseline=[], repeat=[], rounds=[])
        if not diff:
            return
        self.critic.update(status="error", target=sha256(diff.encode()).hexdigest())
        try:
            (path,) = changed_paths(diff)
            request = patch_critic.payload(self.prompt, path, files[path], diff)
            with inference_budget.observe(self.critic_budget):
                response = self._review(request)
            if not isinstance(response, patch_critic.Critique):
                return
            probes = patch_critic.seal(response)
            patch_critic.programs(probes)
            self.critic.update(status="sealed", probes=probes)
        except Exception:
            # A missing review must never erase an otherwise valid edit or leak payloads.
            return
        finally:
            self._review = None

    def rank(self, results, delta, static, prior):
        original = list(results)
        winner = super().rank(results, delta, static, prior)
        files, diffs = self._pair
        c = self.critic
        if not c:
            self._seal(files, diffs[winner] if results[winner] else None)
        outcomes = [None, None]
        if c["status"] == "sealed":
            tests = patch_critic.programs(c["probes"])
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="critic") as pool:
                controls = []
                if not c["rounds"]:
                    controls = [pool.submit(self._check, {}, None, tests) for _ in range(2)]
                jobs = {
                    i: pool.submit(self._check, files, diffs[i], tests)
                    for i in range(2)
                    if results[i]
                }
                if controls:
                    c["baseline"], c["repeat"] = (job.result() for job in controls)
                for i, job in jobs.items():
                    outcomes[i] = job.result()
        selected, reason = critic_rank.decide(
            winner,
            c["baseline"],
            c["repeat"],
            outcomes,
            protected=critic_rank.loses(winner, original, self.policy["weights"]),
        )
        c["rounds"].append(dict(prior=winner, selected=selected, reason=reason, results=outcomes))
        for part in (self.contract, self.judge, self.policy):
            part["rounds"][-1]["selected"] = selected
        return selected

    def repair(self, category):
        advice = super().repair(category)
        c = self.critic
        if category != "independent" or c.get("status") != "sealed":
            return advice
        first = c["rounds"][0]
        result = first["results"][first["selected"]]
        roles = critic_rank.signals(c["baseline"], c["repeat"], result)
        if not roles:
            return advice
        hints = (
            "look for unaffected inputs accidentally covered by the new branch",
            "trace sibling paths missed by a local change",
            "reconsider the default or narrower competing policy",
            "check downstream composition, repeated use and metadata",
        )
        certainty = "Corroborated" if critic_rank.strong(roles) else "Unconfirmed"
        return (
            certainty
            + " review hypotheses (verify independently): "
            + "; ".join(hints[i] for i in roles)
            + ". "
            + advice
        )
