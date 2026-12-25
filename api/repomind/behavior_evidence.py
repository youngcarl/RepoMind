"""Extract bounded, line-addressable observations, never execute or invent an oracle."""

from __future__ import annotations

import ast
import re
import warnings
from collections import Counter
from pathlib import PurePosixPath

from . import indexer, semantic_bridges

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_PROMPT = re.compile(r'''^\s*(?:[ruRU]{0,2}(?:"""|'{3}))?\s*>>>\s*(.+)''')
_CONTRACT = re.compile(
    r"\b(?:returns?|yields?|raises?|throws?|defaults?|must|never|unchanged|otherwise|"
    r"preserves?|requires?|optional|rtype|errors?|warnings?)\b|返回|默认|抛出|必须|保持",
    re.I,
)
_SKIP = frozenset(
    "the and for this that when after before not method code example new should use "
    "with object from using function module class returns return default value values "
    "error type fix bug file only support does expected".split()
)
_MAX = 720


def _parse(source):
    if (
        not isinstance(source, str)
        or len(source) > indexer.MAX_FILE_BYTES
        or len(source.encode("utf-8", "surrogatepass")) > indexer.MAX_FILE_BYTES
        or indexer.has_unsafe_controls(source)
        or indexer.is_sensitive(source)
        or indexer.is_complex_python(source)
    ):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.parse(source)
    except (SyntaxError, ValueError, OverflowError, RecursionError, UnicodeError):
        return None


def _relevance(name, terms, focus):
    key = name.lower().strip("_")
    if not key:
        return 0
    if key in focus:
        return 55
    if key in terms:
        return 40
    parts = set(indexer._tokens(name)) - _SKIP
    hits = parts & terms
    if len(hits) >= 2 or any(len(w) >= 5 for w in hits):
        return 10 + min(10, len(hits) * 3)
    return 0


def _docs(node, lines):
    """Keep both sides of a documented example. No implicit outputs from bare prompts."""
    if not node.body or not isinstance(node.body[0], ast.Expr):
        return
    doc = node.body[0].value
    if not isinstance(doc, ast.Constant) or not isinstance(doc.value, str):
        return
    first, last = doc.lineno, doc.end_lineno
    cursor = first
    while cursor <= last:
        start = cursor
        line = lines[start - 1]
        cursor += 1
        match = _PROMPT.match(line)
        if not match:
            if _CONTRACT.search(line):
                end = start
                while end < min(start + 3, last):
                    next_line = lines[end].strip()
                    if not next_line or next_line.startswith((">>>", '"""', "'''")):
                        break
                    end += 1
                yield "contract", start, end
            continue
        while cursor <= last and lines[cursor - 1].lstrip().startswith("... "):
            cursor += 1
        output = cursor
        while cursor <= last:
            text = lines[cursor - 1].strip()
            if not text or text.startswith((">>>", '"""', "'''")):
                break
            cursor += 1
        if cursor > output and "(" in "".join(lines[start - 1 : output - 1]):
            yield "example", start, cursor - 1


def _walk(node):
    """Do not accidentally attribute another method's branches to this definition."""
    stack = list(reversed(node.body))
    while stack:
        child = stack.pop()
        if isinstance(child, _DEFS):
            continue
        yield child
        stack.extend(ast.iter_child_nodes(child))


def _observations(node, lines):
    yield from _docs(node, lines)
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    args = node.args
    if args.defaults or any(args.kw_defaults):
        end = node.body[0].lineno - 1
        yield "contract", node.lineno, max(node.lineno, end)
    for child in _walk(node):
        if isinstance(child, ast.If) and isinstance(child.body[0], (ast.Raise, ast.Return)):
            yield "guard", child.lineno, child.body[0].end_lineno
        elif isinstance(child, ast.Assert) or (
            isinstance(child, ast.Return) and isinstance(child.value, ast.IfExp)
        ):
            yield "guard", child.lineno, child.end_lineno


def _public_nodes(tree):
    """Do not promote tests embedded inside implementation modules."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, _DEFS) and node.name.startswith(("test_", "Test")):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _candidates(path, tree, lines, terms, focus, anchors, primary):
    pinned = path in primary
    related_modules = {PurePosixPath(p).stem for p in primary}
    related_modules.update(PurePosixPath(p).parent.name for p in primary)
    related_modules.discard("")
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            origin = (node.module or "").rsplit(".", 1)[-1]
            for alias in node.names:
                # Do not treat an import from an unrelated package as a caller
                # solely because it exports a method with the same name.
                aliases[alias.asname or alias.name] = (
                    alias.name if pinned or origin in related_modules else None
                )
    defs = []
    calls = []
    for node in _public_nodes(tree):
        if isinstance(node, ast.Call):
            calls.append(node)
        if isinstance(node, _DEFS):
            score = _relevance(node.name, terms, focus)
            if score:
                defs.append((node, score))
            elif pinned and isinstance(node, ast.ClassDef):
                for kind, start, end in _docs(node, lines):
                    if _relevance(" ".join(lines[start - 1 : end]), terms, focus):
                        yield kind, start, end, 20
    if pinned:
        anchors.update(node.name for node, s in defs if s >= 40)
    for node, score in defs:
        if not pinned and node.name not in anchors and score < 40:
            continue
        for kind, start, end in _observations(node, lines):
            yield kind, start, end, score
    if pinned:
        for kind, start, end in _docs(tree, lines):
            if _relevance(" ".join(lines[start - 1 : end]), terms, focus):
                yield kind, start, end, 20
    imported = set(aliases.values())
    for call in calls:
        fn = call.func
        name = aliases.get(fn.id, fn.id) if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
        if (
            not name
            or name not in anchors
            or (not pinned and name not in imported and not semantic_bridges._specific(name))
        ):
            continue
        yield "consumer", call.lineno, call.end_lineno, 40


def extract(
    files: dict[str, str], prompt: str, pins: list[str], inventory: list[str], *, limit=6
) -> list[dict]:
    """Return verbatim source spans inside the authorized inventory, or abstain."""
    if type(limit) is not int or limit <= 0:
        return []
    text = prompt.partition("\nEdit ONE ")[0]
    first, _, _ = text.partition("\n")
    focus = (
        {s.lower().strip("_") for s in first[7:].split() if s.isidentifier()}
        if first.startswith("Focus: ")
        else set()
    )
    terms = {w for w in indexer._query_weights(text) if len(w) >= 3 and not w.isdigit()} - _SKIP
    if not (terms or focus) or indexer.is_sensitive(prompt) or indexer.has_unsafe_controls(prompt):
        return []
    allowed = {
        p
        for p in inventory
        if isinstance(p, str)
        and p in files
        and semantic_bridges._usable(p)
        and not PurePosixPath(p).stem.startswith(("test_", "benchmark_", "fixture_"))
    }
    primary = set(pins) & allowed
    candidates = []
    anchors = set()
    for path in sorted(allowed, key=lambda p: (p not in primary, p))[:32]:
        source = files[path]
        tree = _parse(source)
        if tree is None:
            continue
        lines = source.splitlines(keepends=True)
        for kind, start, end, relevance in _candidates(
            path, tree, lines, terms, focus, anchors, primary
        ):
            if not start <= end <= start + 15:
                continue
            snippet = "".join(lines[start - 1 : end]).rstrip("\r\n")
            if not snippet.strip() or len(snippet) > _MAX or indexer.is_sensitive(snippet):
                continue
            priority = {"example": 70, "contract": 35, "guard": 30, "consumer": 31}[kind]
            overlap = len(terms.intersection(indexer._tokens(snippet)))
            score = priority + relevance + min(overlap, 8) * 2 + 12 * (path in primary)
            candidates.append((-score, path, start, end, kind, snippet))
    result = []
    kinds = Counter()
    seen = set()
    # Reserve one slot per available kind before considering second witnesses.
    ranked = sorted(candidates)
    first_by_kind = {}
    for candidate in ranked:
        first_by_kind.setdefault(candidate[4], candidate)
    for _, path, start, end, kind, snippet in (*first_by_kind.values(), *ranked):
        if snippet.strip() in seen or kinds[kind] >= 2:
            continue
        if any(r["path"] == path and start <= r["end"] and end >= r["start"] for r in result):
            continue
        seen.add(snippet.strip())
        kinds[kind] += 1
        result.append(dict(path=path, start=start, end=end, snippet=snippet, kind=kind))
        if len(result) >= min(limit, 12):
            break
    return result
