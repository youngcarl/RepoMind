"""Offline, implementation-blind judge. Scores are evidence weights, not probabilities."""

import ast
import re
from hashlib import sha256

from .contract_rules import fingerprint
from .probe_rank import RED

TRUST = 60
KINDS = ("example", "contract", "guard", "consumer")
CONTROLS = (2, 4, 6)


def identifiers(text):
    return {
        sha256(w.encode()).hexdigest()
        for w in re.findall(r"[A-Za-z_]\w{3,}", text)
        if w not in {"return", "from", "self", "True", "False", "None", "class", "raise", "import"}
    }


def receipts(spans):
    rows = []
    for e in spans:
        snippet = e["snippet"]
        rows.append(
            dict(
                path=e["path"],
                start=e["start"],
                end=e["end"],
                kind=e["kind"],
                sha256=sha256(snippet.encode()).hexdigest(),
                symbols=sorted(identifiers(snippet))[:48],
            )
        )
    return rows


def _quality(script, evidence):
    if not script or not fingerprint(script):
        return 0
    # Analyze data provenance without importing or executing the program.
    nodes = ast.parse(script).body
    imported = set()
    derived = set()
    names = set()
    exact = False
    connected = False
    penalty = 0
    for stmt in nodes:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            imported.update(a.asname or a.name.split(".")[0] for a in stmt.names)
            continue
        parts = list(ast.walk(stmt))
        used = {x.id for x in parts if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}
        calls = [x for x in parts if isinstance(x, ast.Call)]
        for call in calls:
            fn = call.func
            token = getattr(fn, "attr", getattr(fn, "id", ""))
            if token:
                names.add(sha256(token.encode()).hexdigest())
            if token in ("strip", "rstrip", "lower", "upper", "sorted", "set", "round", "lstrip"):
                penalty = 15
        if any(
            isinstance(x, ast.ExceptHandler)
            and (x.type is None or getattr(x.type, "id", "") in ("Exception", "BaseException"))
            for x in parts
        ):
            return 0
        if isinstance(stmt, ast.Assert):
            test = stmt.test
            if (
                isinstance(test, ast.Compare)
                and len(test.comparators) == 1
                and ast.dump(test.left) == ast.dump(test.comparators[0])
            ):
                continue
            actual = {x.id for x in ast.walk(test) if isinstance(x, ast.Name)}
            if actual & (derived | imported):
                connected = True
                if isinstance(test, ast.Compare) and any(
                    isinstance(o, (ast.Eq, ast.Is)) for o in test.ops
                ):
                    exact = True
        elif used & (derived | imported):
            derived.update(
                x.id for x in parts if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)
            )
    if not connected:
        return 0
    supports = [e["kind"] for e in evidence if names.intersection(e.get("symbols", ()))]
    bonus = 15 if "example" in supports else 10 if supports else 0
    return 25 + 15 * int(exact) + bonus - penalty


def scores(sources, baseline, repeat, evidence):
    """Two fresh baseline runs must agree. Red controls and duplicates abstain."""
    scores = []
    seen = set()
    for i, (src, base, again) in enumerate(zip(sources, baseline, repeat, strict=True)):
        score = 0
        if (
            src
            and base == again
            and base in ("pass", *RED)
            and (i not in CONTROLS or base == "pass")
        ):
            shape = fingerprint(src)
            if shape and shape not in seen:
                quality = _quality(src, evidence)
                if quality:
                    # Do not mistake an unexpected exception for a proven defect.
                    strength = {"pass": 40, "assertion": 25, "exception": 0}[base]
                    score = min(100, quality + strength)
                    # A novel policy has no baseline oracle. Historical replay showed that
                    # stable red hypotheses often rewarded the wrong implementation.
                    if base == "assertion":
                        score = min(score, 55)
                    elif base == "pass" and i in CONTROLS:
                        score = min(100, score + 5)
                seen.add(shape)
        scores.append(score)
    return scores


def decide(results, weights, base, prior):
    """First protect trusted existing calls, then credit observed repairs."""
    if not all(results):
        return prior
    left, right = results
    usable = [
        i
        for i, w in enumerate(weights)
        if w >= TRUST and left[i] in ("pass", *RED) and right[i] in ("pass", *RED)
    ]

    def grade(result):
        lost = sum(weights[i] for i in usable if base[i] == "pass" and result[i] != "pass")
        fixed = sum(weights[i] for i in usable if base[i] in RED and result[i] == "pass")
        return -lost, fixed

    a, b = grade(left), grade(right)
    return prior if a == b else int(b > a)


def snapshot_assertion(states, digest, expected):
    """Turn a repeatable baseline observation into an exact differential assertion."""
    out = list(states)
    if expected is not None and out[6] == "pass" and digest != expected:
        out[6] = "assertion" if digest is not None else "invalid"
    return out
