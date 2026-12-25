"""Frozen deterministic ranking; importable by the offline report without the SDK."""

STATES = ("pass", "assertion", "exception", "invalid", "error")
RED = ("assertion", "exception")


def rank(baseline, executions, default):
    """Lexicographic preservation, reproduction, boundary. Never reward missing results."""
    if len(executions) != 2 or any(outcome is None for outcome in executions):
        return default
    left, right = executions
    usable = [
        i
        for i in range(3)
        if baseline[i] in ("pass", *RED)
        and (i != 2 or baseline[i] == "pass")
        and left[i] not in ("invalid", "error")
        and right[i] not in ("invalid", "error")
    ]

    def score(outcome):
        lost = sum(baseline[i] == "pass" and outcome[i] != "pass" for i in usable)
        repaired = [
            int(i in usable and baseline[i] in RED and outcome[i] == "pass") for i in (0, 1)
        ]
        return (-lost, *repaired)

    a, b = score(left), score(right)
    return default if a == b else int(b > a)


def differential(control, observed):
    if control is None or observed is None:
        return "unknown"
    return "equal" if control == observed else "drift"


def challenge_rank(baseline, results, default, comparisons):
    # Only compare two successful, measured controls. No credit for missing data.
    if baseline[2] == "pass" and set(comparisons) == {"equal", "drift"}:
        return comparisons.index("equal")
    return rank(baseline, results, default)


def mutation_outcome(original, mutant):
    # No "kill" for an invalid script, a pre-existing failure, or a runner outage.
    greens = [m for s, m in zip(original, mutant, strict=True) if s == "pass"]
    if any(s in RED for s in greens):
        return "killed"
    return "survived" if greens and all(s == "pass" for s in greens) else "unknown"


def repair_strategy(category, execution, challenge):
    if category == "invalid":
        return "reanchor"
    if category == "scope":
        return "scope"
    if category == "upstream":
        return "narrow"
    if not execution.get("rounds"):
        return "contract"
    first = execution["rounds"][0]
    winner = first["selected"]
    tests = first["results"][winner]
    evaluated = challenge["rounds"][0]
    if tests is None:
        return "contract"
    if evaluated["differential"][winner] == "drift" or (
        execution["baseline"][2] == "pass" and tests[2] in RED
    ):
        return "narrow"
    if tests[0] in RED:
        return "trace"
    if tests[1] in RED:
        return "boundary"
    mutant = evaluated["mutant"]
    if mutant and mutant["outcome"] == "survived":
        return "blind_spot"
    if tests[:2] == ["pass", "pass"]:
        return "reinterpret"
    return "contract"
