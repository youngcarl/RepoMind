"""Find contract witnesses in other authorized Python modules without running their code."""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from . import impact, indexer

# Do not spend the edit budget on generic protocol matches between unrelated classes.
_GENERIC = frozenset(
    "add append apply base build call check close copy create data default dict dump dumps error "
    "execute extend filter find format get handle init input items join keys list load loads main "
    "make map match method new open output parse pop process read remove render result run save "
    "set setup split start stop str string update validate value values write".split()
)
_EXCLUDE = frozenset(
    "test tests __tests__ testing spec specs conftest fixtures examples docs benchmarks setup".split()
)
_DEF = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_MAX_PARSE = 16


def _usable(path):
    p = PurePosixPath(path.lower())
    return (
        p.suffix == ".py"
        and indexer.is_safe_path(path)
        and not impact.is_test_file(path)
        and not p.stem.startswith(("tests_", "spec_"))
        and not p.stem.endswith(("_tests", "_spec"))
        and _EXCLUDE.isdisjoint((*p.parts, p.stem))
    )


def _terms(prompt):
    question = prompt.partition("\nEdit ONE ")[0]
    words = set(indexer._query_weights(question))
    return {w for w in words if len(w) >= 3 and not w.isdigit() and w not in _GENERIC}


def _specific(name):
    return len(name) >= 4 and name.lower() not in _GENERIC and not name.startswith("__")


@dataclass
class _Region:
    name: str
    owner: str
    start: int
    end: int
    calls: dict[str, int] = field(default_factory=dict)
    bases: set[str] = field(default_factory=set)
    direct: set[str] = field(default_factory=set)


def _regions(source):
    """One linear AST traversal. Attribute names are evidence, not resolved call targets."""
    if len(source) > indexer.MAX_FILE_BYTES or indexer.is_complex_python(source):
        return []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError, OverflowError):
        return []
    aliases = {
        alias.asname: alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname
    }

    def symbol(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        return node.attr if isinstance(node, ast.Attribute) else ""

    module = _Region("", "", 1, 1)
    regions = [module]
    stack = [(tree, module, "", set())]
    while stack:
        node, region, owner, bases = stack.pop()
        if isinstance(node, _DEF):
            if isinstance(node, ast.ClassDef):
                owner = node.name
                bases = {symbol(base) for base in node.bases} - {""}
            start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
            region = _Region(node.name, owner, start, node.end_lineno or start, bases=bases)
            regions.append(region)
        elif isinstance(node, ast.Call) and (name := symbol(node.func)):
            if isinstance(node.func, ast.Name):
                region.direct.add(name)
            region.calls[name] = min(node.lineno, region.calls.get(name, node.lineno))
        stack.extend((c, region, owner, bases) for c in ast.iter_child_nodes(node))
    return regions


def _anchors(regions, terms, hint):
    """Prefer a locator-confirmed definition; do not expand every import of a large module."""

    def score(r):
        if not r.name:
            return 0
        return (
            10 * (r.name == hint)
            + 6 * (r.name.lower().strip("_") in terms)
            + len(terms.intersection(indexer._tokens(r.name)))
        )

    ranked = sorted(regions, key=lambda r: (-score(r), r.start))
    roots = [r for r in ranked[:2] if score(r)]
    if not roots and len(regions) == 2:
        roots = regions[1:]
    return roots


def _connection(region, root, incoming, outgoing, sibling):
    """Score concrete relationships, not incidental co-occurrence in docstrings."""
    name = root.name
    if name in region.calls and (_specific(name) or (incoming and name in region.direct)):
        return 20 if incoming else 8
    if region.name in root.calls and (
        _specific(region.name) or (outgoing and region.name in root.direct)
    ):
        return 18 if outgoing else 8
    related = (
        root.owner in region.bases
        or region.owner in root.bases
        or any(_specific(b) for b in root.bases & region.bases)
    )
    if region.name == name and (related or (_specific(name) and sibling)):
        return 13 if related else 9
    if region.name in root.bases and (outgoing or _specific(region.name)):
        return 7
    return 0


def choose(
    files: dict[str, str],
    graph,
    refs: list[dict],
    prompt: str,
    pins: list[str],
    inventory: list[str],
) -> list[str]:
    """Return up to three API callers, dependencies or peers within the disclosed inventory."""
    allowed = {p for p in inventory if p in files and _usable(p)}
    anchors = sorted(allowed.intersection(pins))
    if not anchors:
        return []
    edges = {(e["source"], e["target"]) for e in graph.get("edges", ())}
    terms = _terms(prompt)
    roots = []
    header = prompt.partition("\n")[0]
    focus = header[7:].split() if header.startswith("Focus: ") else []
    for p in anchors:
        hint = next((r.get("symbol", "").split(".")[-1] for r in refs if r.get("path") == p), "")
        regions = _regions(files[p])
        if focus and any(r.name == focus[0] for r in regions):
            hint = focus[0]
        roots.extend(_anchors(regions, terms, hint))
    if not roots:
        return []
    names = {root.name for root in roots}
    links = {s for root in roots for s in (*root.calls, *root.bases) if _specific(s)}
    referenced = {r["path"] for r in refs}
    shortlist = sorted(links)[:32]
    neighbors = []
    parents = {PurePosixPath(p).parent for p in anchors}
    for path in sorted(allowed.difference(pins)):
        incoming = any((path, p) in edges for p in anchors)
        outgoing = any((p, path) in edges for p in anchors)
        source = files[path]
        if len(source) > indexer.MAX_FILE_BYTES:
            continue
        named = any(n in source for n in names)
        if not (incoming or outgoing or named or any(n in source for n in shortlist)):
            continue
        nearby = PurePosixPath(path).parent in parents
        priority = 4 * (incoming or outgoing) + 3 * named + (path in referenced) + nearby
        neighbors.append((-priority, path, incoming, outgoing, nearby))

    scored = []
    for _, path, incoming, outgoing, nearby in sorted(neighbors)[:_MAX_PARSE]:
        best = 0
        for region in _regions(files[path]):
            strength = max(_connection(region, r, incoming, outgoing, nearby) for r in roots)
            if strength:
                words = set(indexer._tokens(region.name + " " + region.owner))
                best = max(best, strength + min(3, len(terms & words)))
        if best:
            scored.append((-(best + (path in referenced)), path))
    return [path for _, path in sorted(scored)[:3]]


def focus(source: str, prompt: str, primary: str, limit: int) -> str:
    """Return a single verbatim window, centered on the relevant declaration or call."""
    if limit <= 0:
        return ""
    if len(source) <= limit:
        return source
    terms = _terms(prompt)
    header = prompt.partition("\n")[0]
    hint = header[7:].split() if header.startswith("Focus: ") else []
    if hint:
        terms.add(hint[0].strip("_").lower())
    # A pinned excerpt may have intentional gaps or start mid-function; do not parse it.
    nearby = set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", primary[:26000]))
    for original, alias in re.findall(r"\b(\w+)\s+as\s+(\w+)", primary[:26000]):
        if alias in nearby:
            nearby.add(original)
    nearby = {s for s in nearby if _specific(s)}
    names = {n for n in nearby if n.lower().strip("_") in terms}
    lines = source.splitlines(keepends=True)
    best = (0, 0, 0)
    for region in _regions(source):
        name = region.name
        direct = 9 * (name in names) + 6 * (name in nearby) + 4 * (name.lower().strip("_") in terms)
        direct += min(3, len(terms.intersection(indexer._tokens(name))))
        best = max(best, (direct, -region.start, -region.end))
        for call, line in region.calls.items():
            signal = (
                13 * (call in names) + 4 * (call in nearby) + 3 * (call.lower().strip("_") in terms)
            )
            best = max(best, (signal, -line, -line))
    if not best[0]:
        return source[:limit]
    start, end = -best[1] - 1, -best[2]
    left = sum(map(len, lines[:start]))
    span = sum(map(len, lines[start:end]))
    margin = max(0, limit - span) // 3
    offset = min(max(0, left - margin), len(source) - limit)
    if 0 < offset < left:
        offset = source.find("\n", offset, left) + 1 or offset
    return source[offset : offset + limit]
