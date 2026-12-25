"""Select complete Python definitions within one approved pinned source."""

import ast
import warnings
from bisect import bisect_left, bisect_right
from itertools import accumulate

from . import grounded, indexer

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def _start(node):
    return node.decorator_list[0].lineno if node.decorator_list else node.lineno


def _links(node):
    """Direct references only. Never interpret strings, import or execute the module."""
    calls, reads, writes = set(), set(), set()
    for part in ast.walk(node):
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Name):
            calls.add(part.func.id)
        if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name):
            if part.value.id in ("self", "cls"):
                (reads if isinstance(part.ctx, ast.Load) else writes).add(part.attr)
    return calls, reads, writes


def _related(tree, ref, hints):
    functions = []
    bases = {}
    for node in tree.body:
        if isinstance(node, _FUNCTION):
            functions.append(("", node))
        elif isinstance(node, ast.ClassDef):
            bases[node.name] = {base.id for base in node.bases if isinstance(base, ast.Name)}
            functions.extend((node.name, f) for f in node.body if isinstance(f, _FUNCTION))

    def matches(owner, f):
        name = f"{owner}.{f.name}" if owner else f.name
        return name == ref["symbol"] and _start(f) <= ref["start"] <= f.end_lineno

    hit = next((pair for pair in functions if matches(*pair)), None)
    if not hit:
        return None, []
    owner, primary = hit
    calls, reads, writes = _links(primary)
    ranked = []
    for other, f in functions:
        if f is primary:
            continue
        same = owner and (owner == other or owner in bases.get(other, ()) or other in bases[owner])
        other_calls, other_reads, other_writes = _links(f)
        if (not other and f.name in calls) or (same and f.name in reads):
            score = 10
        elif (not owner and primary.name in other_calls) or (same and primary.name in other_reads):
            score = 9
        elif same and (writes & other_reads or reads & other_writes):
            score = 8
        elif same and f.name == primary.name:
            score = 7
        elif f.name != primary.name and f.name in hints:
            score = 4
        else:
            continue
        ranked.append((score + 3 * (f.name in hints), f))
    return primary, [f for _, f in sorted(ranked, key=lambda pair: -pair[0])]


def _merge(spans, distance=0):
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1] + distance:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    return merged


def _ranges(starts, primary, related, size):
    """Reserve whole bodies first; spend the rest on surrounding conventions."""

    def span(f):
        return [starts[_start(f) - 1], starts[f.end_lineno]]

    anchor = span(primary)
    spans = [anchor]
    for f in related:
        trial = _merge([*spans, span(f)], distance=size // 12)
        cost = sum(b - a for a, b in trial) + (len(trial) - 1) * len(grounded.GAP)
        if len(trial) <= 3 and cost <= size:
            spans = trial
    if len(spans) < 2:
        return []
    spare = size - sum(b - a for a, b in spans) - (len(spans) - 1) * len(grounded.GAP)
    padded = []
    for a, b in spans:
        extra = spare * (2 if a <= anchor[0] < b else 1) // (len(spans) + 1)
        left = max(0, min(a - extra // 3, starts[-1] - (b - a + extra)))
        start = starts[bisect_left(starts, left)]
        end = starts[bisect_right(starts, start + b - a + extra) - 1]
        padded.append((start, end))
    # Keep the semantic anchors even if the padding would merge every window.
    merged = _merge(padded)
    return merged if len(merged) > 1 else spans


def focus(window, source, graph, refs, prompt, size):
    """Fall back to the original lexical split for unsupported or ambiguous scopes."""
    path = window["path"]
    if len(source) <= size or grounded.GAP in source:
        return
    ref = next((r for r in refs if r["path"] == path), None)
    if not ref:
        return
    parts = []
    if path.lower().endswith((".py", ".pyi")) and not indexer.is_complex_python(source):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(source)
        except (SyntaxError, RecursionError, ValueError, OverflowError):
            tree = None
        if tree is not None:
            header = prompt.partition("\n")[0]
            hints = set(header[7:].split()) if header.startswith("Focus: ") else set()
            primary, related = _related(tree, ref, hints)
            starts = list(accumulate(map(len, source.splitlines(keepends=True)), initial=0))
            if related and len(starts) == source.count("\n") + 1 + int(not source.endswith("\n")):
                parts = _ranges(starts, primary, related, size)
    if not parts:
        return grounded.split_window(window, source, graph, refs, prompt, size)
    text = grounded.GAP.join(source[a:b] for a, b in parts)
    window.update(
        text=text,
        parts=parts,
        start=bisect_right(starts, parts[0][0]),
        end=bisect_left(starts, parts[-1][1]),
    )
