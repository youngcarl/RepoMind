"""A blind decision rule. This module has no access to upstream grades or reference fixes."""

RED = {"assertion", "exception"}


def signals(baseline, repeat, result):
    """A failing new behavior is not evidence of regression without two green controls."""
    if not result:
        return ()
    return tuple(
        i
        for i, (base, again, state) in enumerate(zip(baseline, repeat, result, strict=True))
        if base == again == "pass" and state in RED
    )


def strong(indices):
    # Overreach and a guessed alternative may be the same incorrect scope assumption.
    # Require a second role and actual omission/interaction evidence.
    roles = set(indices)
    return len(roles) >= 2 and bool(roles & {1, 3})


def loses(prior, outcomes, weights):
    """Do not overturn a fix if the challenger loses an earlier trusted check."""
    if not all(outcomes):
        return False
    from .policy_rank import TRUST

    return any(
        left == "pass" and right != "pass" and score >= TRUST
        for left, right, score in zip(outcomes[prior], outcomes[1 - prior], weights, strict=True)
    )


def decide(prior, baseline, repeat, results, *, protected=False):
    """Require a clean challenger that positively fixes every stable failing witness."""
    if not baseline or not results[prior]:
        return prior, "unavailable"
    alerts = signals(baseline, repeat, results[prior])
    if not alerts:
        return prior, "quiet"
    if not strong(alerts):
        return prior, "advisory"
    other = results[1 - prior]
    if not other:
        return prior, "unpaired"
    # An exception, skipped test or invalid program is never a win. A challenger
    # must also preserve every other reproducibly green control.
    for i, (a, b) in enumerate(zip(baseline, repeat, strict=True)):
        if a == b == "pass" and other[i] != "pass":
            return prior, "conflict"
    if protected:
        return prior, "protected"
    return 1 - prior, "corroborated"
