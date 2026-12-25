"""Replayable contract checks and ranking. Only standard library plus the v8 ranker."""

import ast
import re
import warnings

from .probe_rank import RED, challenge_rank

# Match observable operations, never repository identities or benchmark metadata.
FACETS = {
    "roundtrip": (
        r"parse|transpil|serializ|convert|dialect|render|cast|read.{0,24}write|format",
        "Follow input -> internal representation -> consumer. Check default and explicit output, reverse conversion, exact casing, delimiters and nesting.",
    ),
    "ordering": (
        r"sort|order|uniqu|duplicat|iterat|determin|random|multiple|travers|sequence",
        "Check cardinality AND order, ties, repeated calls, stable duplicates, iterator exhaustion, and the empty result.",
    ),
    "validation": (
        r"invalid|error|raise|exception|crash|unsupported|fail|reject|warning|miss|empty|undefined",
        "Decide support vs reject from peer APIs. Preserve precise exception type, error text and warning locations, including legitimate negative cases.",
    ),
    "dispatch": (
        r"method|class|inherit|provider|implementation|support|property|argument|parameter|function|option|flag",
        "Trace public name and signature through wrappers, default arguments, child classes and alternate entry points. Match established extension hooks.",
    ),
    "representation": (
        r"byte|unicode|newline|crlf|whitespace|indent|text|file|layout|html|markdown|string|encoding",
        "Compare exact bytes or characters including separators, trailing whitespace, mixed endings, quoting and already-canonical input. Avoid lossy cleanup.",
    ),
    "state": (
        r"mutat|state|chang|updat|set\b|remove|reset|delete|cache|side.effect|in.place|copy",
        "Check the second operation on the same instance. Compare return vs mutation, invalidation vs recomputation and retained sibling fields.",
    ),
    "boundary": (
        r"range|limit|depth|size|length|nan\b|date|time|number|index|overflow|negative|zero",
        "Probe immediately below, at and above the threshold. Distinguish omitted, false, zero and empty inputs and preserve units and types.",
    ),
    "interface": (
        r"$",
        "Inspect the real caller and an existing sibling before choosing the public return value, default, and failure mode.",
    ),
}


def facets(prompt):
    # The locator appends the same editing instructions to every issue.
    prompt = prompt.partition("\nEdit ONE ")[0]
    hits = []
    for i, (key, (pattern, _)) in enumerate(FACETS.items()):
        if key == "interface":
            continue
        found = list(re.finditer(r"\b(?:" + pattern + ")", prompt, re.I))
        if found:
            hits.append((-len(found), found[0].start(), i, key))
    return [key for *_, key in sorted(hits)[:3]] or ["interface"]


def fingerprint(program):
    """Reject obvious vacuity and catch duplicate checks with only literal changes.

    This is a quality filter, not an execution sandbox or proof of a correct oracle.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(program)
        if not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in tree.body):
            return None
        tests = [n.test for n in tree.body if isinstance(n, ast.Assert)]
        useful = False
        for test in tests:
            if (
                isinstance(test, ast.Compare)
                and len(test.comparators) == 1
                and ast.dump(test.left) == ast.dump(test.comparators[0])
            ):
                continue
            if any(isinstance(n, ast.Name) for n in ast.walk(test)):
                useful = True
        if not useful or not any(isinstance(n, ast.Call) for n in ast.walk(tree)):
            return None
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                node.value = type(node.value).__name__
        return ast.dump(tree)
    except (SyntaxError, ValueError, TypeError, RecursionError, OverflowError):
        return None


def contract_rank(baseline, results, static, delta, base2, extra):
    """Never compare missing executions. Regressions count only on calibrated controls."""
    prior = challenge_rank(baseline, results, static, delta)
    if not all(results) or not all(extra) or set(delta) == {"equal", "drift"}:
        return prior
    base = baseline + base2
    both = [checks + additional for checks, additional in zip(results, extra, strict=True)]
    eligible = [
        i
        for i, b in enumerate(base)
        if b in ("pass", *RED) and all(outcome[i] in ("pass", *RED) for outcome in both)
    ]

    def score(outcome):
        lost = sum(base[i] == "pass" and outcome[i] != "pass" for i in eligible)
        # A transfer may exercise the requested change, while compatibility
        # is solely a negative control; never reward a failing control turning green.
        fixed = [int(i in eligible and base[i] in RED and outcome[i] == "pass") for i in (0, 3, 1)]
        return (-lost, *fixed)

    a, b = map(score, both)
    return prior if a == b else int(b > a)


def escalation(category, execution, contract):
    if category == "invalid":
        return "anchor"
    if category in ("scope", "upstream"):
        return "preserve"
    first = execution["rounds"][0]
    chosen = first["selected"]
    original = first["results"][chosen]
    extra = contract["rounds"][0]["results"][chosen]
    if not original or not extra:
        return "reconstruct"
    if contract["baseline"][1] == "pass" and extra[1] in RED:
        return "preserve"
    if extra[0] in RED and contract["baseline"][0] in ("pass", *RED):
        return "consumer"
    if original == ["pass"] * 3:
        if all(r == ["pass"] * 3 for r in first["results"]) and all(
            e == ["pass", "pass"] for e in contract["rounds"][0]["results"]
        ):
            return "shared_assumption"
        return "missing_requirement"
    return "reconstruct"
