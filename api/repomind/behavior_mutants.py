"""One deterministic, static negative control for an isolated behavioral probe.

Only the runner consumes the diff (its context can include undisplayed lines).
A syntactic change is not proof that a probe observes a behavioral difference.
"""

from __future__ import annotations

import ast
import re
import warnings
from heapq import nsmallest
from itertools import accumulate
from pathlib import PurePosixPath

from . import anchors, grounded, indexer, sandbox
from .impact import is_test_file

_PRIORITY = {"comparison": 0, "boolean": 1, "arithmetic": 2, "condition": 3, "return": 4}
KINDS = frozenset(_PRIORITY)
_MAX_SOURCES = 12
_MAX_TRIALS = 8
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_PROTECTED = re.compile(
    r"(?:^|[^a-z])(?:tests?|conftest|setup|security|auth\w*|permissions?|passwords?|"
    r"credentials?|secrets?|tokens?|admin|sandbox|policy|crypto|signatures?)(?:$|[^a-z])",
    re.I,
)
_SKIP = (
    *_FUNCTION,
    ast.ClassDef,
    ast.Lambda,
    ast.Global,
    ast.Nonlocal,
    ast.While,
    ast.For,
    ast.AsyncFor,
    ast.comprehension,
    ast.Yield,
    ast.YieldFrom,
)
_OPS = {
    ast.Lt: (b"<", b"<="),
    ast.LtE: (b"<=", b"<"),
    ast.Gt: (b">", b">="),
    ast.GtE: (b">=", b">"),
    ast.Eq: (b"==", b"!="),
    ast.NotEq: (b"!=", b"=="),
    ast.Is: (b"is", b"is not"),
    ast.IsNot: (b"is not", b"is"),
    ast.In: (b"in", b"not in"),
    ast.NotIn: (b"not in", b"in"),
    ast.And: (b"and", b"or"),
    ast.Or: (b"or", b"and"),
    ast.Add: (b"+", b"-"),
    ast.Sub: (b"-", b"+"),
}


def _eligible(path, text, snippet):
    return (
        isinstance(path, str)
        and path.endswith(".py")
        and sandbox._path_ok(path)
        and not is_test_file(path)
        and not _PROTECTED.search(path)
        and isinstance(text, str)
        and isinstance(snippet, str)
        and 0 < len(snippet) <= sandbox.MAX_FILE_BYTES + 2 * len(grounded.GAP)
        and 0 < len(text) <= sandbox.MAX_FILE_BYTES
        and len(text.encode()) <= sandbox.MAX_FILE_BYTES
        and text.count("\n") <= sandbox.MAX_FILE_LINES
        and grounded.GAP not in text
        and not sandbox._FORBIDDEN.search(text)
        and not indexer.is_sensitive(text)
    )


def _windows(original, snippet, edits):
    """Map distinct approved pieces to byte offsets after simultaneous primary edits."""
    changes = []
    for edit in edits:
        old = edit["before"]
        end = original.index(old) + len(old)
        changes.append((end, len(edit["after"].encode()) - len(old.encode())))

    def offset(pos):
        return len(original[:pos].encode()) + sum(delta for end, delta in changes if end <= pos)

    pieces = snippet.split(grounded.GAP, 3)
    if len(pieces) > 3:
        return []
    previous = -1
    windows = []
    for piece in pieces:
        start = original.find(piece)
        if not piece or start <= previous or original.find(piece, start + 1) != -1:
            return []
        previous = start + len(piece)
        windows.append((offset(start), offset(previous)))
    return windows


def _functions(tree):
    for node in tree.body:
        if not isinstance(node, (ast.ClassDef, *_FUNCTION)):
            continue
        if node.name.lower().startswith("test") or _PROTECTED.search(node.name):
            continue
        if isinstance(node, _FUNCTION):
            yield node
        elif not any(
            getattr(b, "id", getattr(b, "attr", "")).endswith("TestCase") for b in node.bases
        ):
            yield from _functions(node)


def _safe_function(fn):
    for stmt in fn.body:
        for node in ast.walk(stmt):
            if isinstance(node, _SKIP):
                return False
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name == fn.name or name in sandbox._RISKY_CALLS or _PROTECTED.search(name):
                    return False
    return True


def _sites(node, line):
    """Single-line byte spans; avoid rewriting source with ast.unparse."""
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        kind, left, op, right = "comparison", node.left, node.ops[0], node.comparators[0]
    elif isinstance(node, ast.BoolOp) and len(node.values) == 2:
        kind, left, op, right = "boolean", node.values[0], node.op, node.values[1]
    elif isinstance(node, ast.BinOp):
        kind, left, op, right = "arithmetic", node.left, node.op, node.right
    elif isinstance(node, (ast.If, ast.IfExp)):
        test = node.test
        if test.lineno == test.end_lineno and isinstance(
            test, (ast.Name, ast.Attribute, ast.Call, ast.Compare, ast.BoolOp, ast.UnaryOp)
        ):
            old = line[test.col_offset : test.end_col_offset]
            yield "condition", test.col_offset, test.end_col_offset, b"not (" + old + b")"
        return
    elif isinstance(node, ast.Return) and node.value is not None:
        value = node.value
        if value.lineno != value.end_lineno or value.lineno != node.lineno:
            return
        start, end = value.col_offset, value.end_col_offset
        if isinstance(value, ast.Constant):
            if isinstance(value.value, bool):
                yield "return", start, end, b"False" if value.value else b"True"
            elif type(value.value) is int:
                yield "return", start, end, b"1" if value.value == 0 else b"0"
        if isinstance(value, (ast.Compare, ast.BoolOp)):
            yield "condition", start, end, b"not (" + line[start:end] + b")"
        elif isinstance(value, (ast.Name, ast.Attribute, ast.Call, ast.BinOp, ast.Subscript)):
            yield "return", start, end, b"None"
        return
    else:
        return

    if type(op) not in _OPS or left.end_lineno != right.lineno or left.end_lineno != node.lineno:
        return
    old, new = _OPS[type(op)]
    gap = line[left.end_col_offset : right.col_offset]
    if gap.strip() == old:
        start = left.end_col_offset + gap.index(old)
        yield kind, start, start + len(old), new


def _expressions(stmt):
    """Visit executable predicates and results, not defaults, annotations or call arguments."""
    if isinstance(stmt, (ast.If, ast.Return)):
        yield stmt
        expr = stmt.test if isinstance(stmt, ast.If) else stmt.value
    elif isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
        expr = stmt.value
    elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        expr = stmt.value
    else:
        return
    pending = [expr]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Compare, ast.BoolOp, ast.BinOp, ast.IfExp, ast.UnaryOp)):
            yield node
            pending.extend(ast.iter_child_nodes(node))


def _candidates(path, source, windows, terms, changed):
    if not windows or indexer.is_complex_python(source):
        return
    tree = ast.parse(source, path)
    rows = source.encode().split(b"\n")
    starts = list(accumulate((len(row) + 1 for row in rows), initial=0))
    path_score = len(terms.intersection(indexer._tokens(PurePosixPath(path).stem)))
    for fn in _functions(tree):
        if not _safe_function(fn):
            continue
        header = starts[fn.lineno - 1]
        paren = rows[fn.lineno - 1].find(b"(", fn.col_offset)
        visible = any(a <= header + fn.col_offset < header + paren <= b for a, b in windows)
        exact = visible and fn.name.lower().strip("_") in terms
        score = len(terms.intersection(indexer._tokens(fn.name))) if visible else 0
        for stmt in ast.walk(fn):
            for node in _expressions(stmt):
                pos = node.test if isinstance(node, (ast.If, ast.IfExp)) else node
                row = pos.lineno - 1
                if changed is not None and (path, "new", row + 1) not in changed:
                    continue
                line = rows[row]
                if len(line) > 1024 or _PROTECTED.search(line.decode()):
                    continue
                for kind, lo, hi, replacement in _sites(node, line):
                    start, end = starts[row] + lo, starts[row] + hi
                    for a, b in windows:
                        # Seeing a lone operator is not seeing the expression.
                        if (
                            a
                            <= starts[row] + pos.col_offset
                            <= start
                            < end
                            <= starts[pos.end_lineno - 1] + pos.end_col_offset
                            <= b
                        ):
                            part = line[max(0, a - starts[row]) : b - starts[row]].decode()
                            overlap = len(terms.intersection(indexer._tokens(part)))
                            rank = (-exact, -score, -overlap, -path_score, _PRIORITY[kind])
                            yield rank, path, start, end, kind, replacement, a, b


def _anchor(path, source, start, end, replacement, a, b):
    """Grow context within one visible interval, never across a gap."""
    data = source.encode()
    left = data.rfind(b"\n", a, start) + 1
    right = data.find(b"\n", end, b)
    for _ in range(4):
        left, right = max(a, left), b if right == -1 else right
        old = data[left:right]
        if len(old) > sandbox.MAX_TEXT_BYTES:
            break
        if data.find(old) == left and data.find(old, left + 1) == -1:
            after = data[left:start] + replacement + data[end:right]
            edit = {"path": path, "before": old.decode(), "after": after.decode()}
            if not grounded.anchor_problem({path: source}, {path: data[a:b].decode()}, [edit]):
                return edit
            break
        left = data.rfind(b"\n", a, left - 1) + 1 if left > a else a
        right = data.find(b"\n", right + 1, b)
    return None


def _verified(files, updated):
    return [c["status"] for c in sandbox.verify(files, updated)[:3]] == ["passed"] * 3


def mutate(
    files: dict[str, str], sources: dict[str, str], prompt: str, *, edits: list[dict] | None = None
) -> tuple[str, str] | None:
    """Return a full diff against files, or abstain. Never run inspected code."""
    try:
        if not isinstance(sources, dict) or not 1 <= len(sources) <= _MAX_SOURCES:
            return None
        terms = set(indexer._tokens(prompt[:16384]))
        originals = {p: files[p] for p in sources if _eligible(p, files.get(p), sources[p])}
        current, changed = originals, None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            if edits is not None:
                current, patch = sandbox.validate_edits(originals, edits)
                if grounded.anchor_problem(originals, sources, edits) or not _verified(
                    originals, current
                ):
                    return None
                changed = anchors.changed_lines(patch)
            candidates = []
            for path in sorted(current):
                local = [e for e in edits or () if e["path"] == path]
                if changed is not None and not local:
                    continue
                spans = _windows(originals[path], sources[path], local)
                if local and not spans:
                    return None
                try:
                    candidates.extend(
                        nsmallest(
                            _MAX_TRIALS, _candidates(path, current[path], spans, terms, changed)
                        )
                    )
                except (SyntaxError, ValueError, RecursionError, OverflowError):
                    continue
            for _, path, start, end, kind, *site in nsmallest(_MAX_TRIALS, candidates):
                try:
                    edit = _anchor(path, current[path], start, end, *site)
                    if edit is None:
                        continue
                    updated, delta = sandbox.validate_edits(current, [edit])
                    if updated == originals or not _verified(originals, updated):
                        continue
                    diff = delta if edits is None else sandbox._patch(originals, updated)[1]
                    return kind, diff
                except ValueError:
                    continue
    except (
        LookupError,
        AttributeError,
        TypeError,
        ValueError,
        SyntaxError,
        RecursionError,
        OverflowError,
    ):
        return None
    return None
