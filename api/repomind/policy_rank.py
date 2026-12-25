"""Symmetric, abstaining policy judge. Pure stdlib; no candidate or grader source."""

import ast

from . import test_judge as judge
from .contract_rules import fingerprint
from .probe_rank import RED

TRUST = 60
# Positive controls, problem-facing contracts, and contested interpretations.
CONTROLS = (2, 4, 6)
CORE = (0, 3, 9)
POLICIES = (5, 8)
EDGES = (1, 7)


def _sound(src):
    """Exclude trivially satisfiable or disconnected assertions."""
    try:
        tree = ast.parse(src)
    except (ValueError, SyntaxError, RecursionError):
        return False
    bound = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(x.asname or x.name.split(".")[0] for x in node.names)
        elif isinstance(node, ast.Assert):
            t = node.test
            if isinstance(t, ast.BoolOp) and isinstance(t.op, ast.Or):
                if any(isinstance(o, ast.Constant) and o.value for o in t.values):
                    continue
            if isinstance(t, ast.Compare) and any(
                ast.dump(t.left) == ast.dump(x) for x in t.comparators
            ):
                continue
            if any(isinstance(x, ast.Name) and x.id in bound for x in ast.walk(t)):
                return True
        else:
            writes = {
                n.id
                for n in ast.walk(node)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }
            reads = {
                n.id
                for n in ast.walk(node)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
            }
            related = bool(reads & bound)
            bound -= writes
            if related:
                bound |= writes
    return False


def weights(sources, base, repeat, evidence):
    """A working baseline supports non-regression, not the proposed solution.
    A stable red assertion can be useful for repair even if the current API fails it.
    Competing policies are diagnostics, never independently authoritative.
    """
    values = []
    seen = set()
    for i, (s, a, b) in enumerate(zip(sources, base, repeat, strict=True)):
        shape = fingerprint(s) if s else None
        w = 0
        if shape and shape not in seen and a == b and a in ("pass", *RED) and _sound(s):
            q = judge._quality(s, evidence)
            if q:
                seen.add(shape)
                if i in POLICIES:
                    w = min(49, q + 5)
                elif i in CONTROLS:
                    w = min(96, q + 43) if a == "pass" else 0
                elif i in CORE:
                    if a == "assertion":
                        w = min(85, q + 23)
                    elif a == "exception":
                        w = min(54, q + 8)
                    else:
                        w = min(58, q + 10)
                else:
                    w = min(78, q + 25) if a == "pass" else min(54, q + 5)
        values.append(w)
    return values


def decide(results, weights, base, static, prior, delta):
    """Inconclusive trials defer to the pre-execution screen, not a weak assertion.
    Correlated opinions cast one vote per family. No winner is rewarded for missing data.
    """
    if not all(results):
        return prior, "unpaired"
    a, b = results

    def vote(i):
        if weights[i] < TRUST or a[i] not in ("pass", *RED) or b[i] not in ("pass", *RED):
            return 0
        return int(b[i] == "pass") - int(a[i] == "pass")

    def direction(group):
        signs = {vote(i) for i in group} - {0}
        return next(iter(signs)) if len(signs) == 1 else 0

    if any({vote(i) for i in group} >= {-1, 1} for group in (CONTROLS, CORE, EDGES)):
        return static, "conflict"
    guard = direction(CONTROLS)
    core = direction(CORE)
    edge = direction(EDGES)
    if base[2] == "pass" and weights[2] >= TRUST and set(delta) == {"equal", "drift"}:
        drift = 1 if delta[1] == "equal" else -1
        if not guard or guard == drift:
            guard = drift
        else:
            return static, "conflict"
    # A broad feature that breaks an established control needs stronger evidence.
    # When a control itself sits on the disputed boundary, one apparent
    # regression is not a mandate to side with the previous implementation.
    if guard:
        if core == -guard or edge == -guard:
            return static, "conflict"
        if weights[2] >= TRUST and set(delta) == {"equal", "drift"}:
            return int(guard > 0), "protection"
        if sum(vote(i) == guard for i in CONTROLS) >= 2 or guard in (edge, core):
            return int(guard > 0), "protection"
        return static, "abstain"
    if core:
        if edge == -core:
            return static, "conflict"
        # A lone speculative success must not outrank a coherent rival contract.
        counter = any(
            weights[i] > 0
            and (a[i] if core == 1 else b[i]) == "pass"
            and (b[i] if core == 1 else a[i]) in RED
            for i in POLICIES
        )
        if counter and sum(vote(i) == core for i in CORE) < 2:
            return static, "rival"
        if sum(vote(i) == core for i in CORE) >= 2 or edge == core:
            return int(core > 0), "corroborated"
    return static, "abstain"
