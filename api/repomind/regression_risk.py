"""Advisory Python patch ranking, based only on the editor's visible windows."""

from __future__ import annotations

import ast
import warnings
from collections import Counter, defaultdict
from textwrap import dedent

from . import change_gate_python, grounded, indexer, wire

# One vote per signal per proposal. Weak signals alone should not displace a
# candidate: a deleted branch can be a simplification, and a rewrite necessary.
_WEIGHTS = {
    "no_effect": 8,
    "swallowed_error": 6,
    "api_break": 6,
    "constant_result": 5,
    "default_changed": 4,
    "branch_loss": 2,
    "broad_rewrite": 2,
}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _windows(sources, edits):
    """Reconstruct each touched piece independently, using ORIGINAL offsets."""
    by_path = defaultdict(list)
    for edit in edits:
        by_path[edit["path"]].append(edit)
    for path, changes in by_path.items():
        text = sources.get(path, "")
        if not path.endswith((".py", ".pyi")) or not text or len(text) > wire.LIMIT:
            yield None
            continue
        pieces = text.split(grounded.GAP)
        matches = defaultdict(list)
        for edit in changes:
            old, new = edit["before"], edit["after"]
            if not old or max(len(old), len(new)) > 8192:
                yield None
                continue
            hits = [(i, piece.find(old)) for i, piece in enumerate(pieces) if old in piece]
            if len(hits) != 1:
                yield None
                continue
            i, start = hits[0]
            if pieces[i].find(old, start + 1) != -1:
                yield None
                continue
            matches[i].append((start, start + len(old), new))
        for i, spans in matches.items():
            before = after = pieces[i]
            end = len(before)
            for start, stop, new in sorted(spans, reverse=True):
                if stop > end:
                    yield None
                    break
                after = after[:start] + new + after[stop:]
                end = start
            else:
                yield before, after


def _tree(text):
    if indexer.is_complex_python(text):
        raise ValueError
    try:
        return ast.parse(text)
    except IndentationError:
        # The window may start inside a class or function.
        return ast.parse(dedent(text))


def _defaults(tree):
    defaults = {}
    for name, definitions in change_gate_python._exports(tree).items():
        if len(definitions) != 1 or not isinstance(definitions[0], _FUNCTIONS):
            continue
        args = definitions[0].args
        positional = args.posonlyargs + args.args
        pairs = zip(reversed(positional), reversed(args.defaults))
        for arg, value in (*pairs, *zip(args.kwonlyargs, args.kw_defaults)):
            if value is not None:
                defaults[name, arg.arg] = ast.dump(value)
    return defaults


def _broad(kind):
    if isinstance(kind, ast.Tuple):
        return any(_broad(t) for t in kind.elts)
    if isinstance(kind, ast.Attribute) and isinstance(kind.value, ast.Name):
        return kind.value.id == "builtins" and kind.attr in {"Exception", "BaseException"}
    return kind is None or isinstance(kind, ast.Name) and kind.id in {"Exception", "BaseException"}


def _literal(value):
    if isinstance(value, ast.Constant):
        return True
    if isinstance(value, ast.UnaryOp) and isinstance(value.op, (ast.UAdd, ast.USub)):
        return isinstance(value.operand, ast.Constant)
    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        return all(isinstance(item, ast.Constant) for item in value.elts)
    return isinstance(value, ast.Dict) and not value.keys


def _facts(tree):
    branches = swallowed = calls = 0
    dynamic, literal = Counter(), Counter()
    stack = [(tree, ())]
    while stack:
        node, scope = stack.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            scope = (*scope, node.name)
        if isinstance(node, ast.ExceptHandler) and _broad(node.type):
            swallowed += not any(isinstance(n, ast.Raise) for n in ast.walk(node))
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            branches += 1 + bool(node.orelse)
        elif isinstance(node, ast.Match):
            branches += len(node.cases)
        elif isinstance(node, ast.IfExp):
            branches += 1
        if isinstance(node, ast.Call):
            calls += 1
        if isinstance(node, (ast.Return, ast.Assign, ast.AnnAssign)):
            key = "return"
            if not isinstance(node, ast.Return):
                key = ast.dump(node.targets[0] if isinstance(node, ast.Assign) else node.target)
            value = node.value
            if value is None:
                if isinstance(node, ast.Return):
                    literal[scope, key] += 1
            elif any(isinstance(n, ast.Call) for n in ast.walk(value)):
                dynamic[scope, key] += 1
            elif _literal(value):
                literal[scope, key] += 1
        stack.extend((child, scope) for child in ast.iter_child_nodes(node))
    return branches, swallowed, calls, dynamic, literal


def _risks(old, new):
    if next(change_gate_python.compatibility(old, new), None):
        yield "api_break"
    before, after = _defaults(old), _defaults(new)
    if any(before[key] != after[key] for key in before.keys() & after.keys()):
        yield "default_changed"
    branches, swallowed, calls, dynamic, literal = _facts(old)
    remaining, caught, invoked, computed, constants = _facts(new)
    if caught > swallowed:
        yield "swallowed_error"
    if remaining < branches:
        yield "branch_loss"
    if invoked < calls and (dynamic - computed).keys() & (constants - literal).keys():
        yield "constant_result"


def _lines(text):
    return Counter(s for line in text.splitlines() if (s := line.strip()) and not s.startswith("#"))


def assess(sources: dict[str, str], edits: list[dict]) -> tuple[int, tuple[str, ...]]:
    """Score already validated candidates, never applying or executing code.

    A partial or unparseable window is not evidence of a no-op. Return only
    fixed labels, even when the parser encounters private source data.
    """
    if not 1 <= len(edits) <= wire.MAX_EDITS:
        return 0, ()
    signals = set()
    unchanged = True
    removed = added = 0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        for window in _windows(sources, edits):
            if window is None:
                unchanged = False
                continue
            before, after = window
            try:
                old, new = _tree(before), _tree(after)
                if ast.dump(old) == ast.dump(new):
                    continue
                unchanged = False
                signals.update(_risks(old, new))
                a, b = _lines(before), _lines(after)
                removed += (a - b).total()
                added += (b - a).total()
            except (SyntaxError, ValueError, RecursionError, OverflowError):
                unchanged = False
    if unchanged:
        signals.add("no_effect")
    if min(removed, added) >= 20:
        signals.add("broad_rewrite")
    labels = tuple(key for key in _WEIGHTS if key in signals)
    return sum(_WEIGHTS[key] for key in labels), labels
