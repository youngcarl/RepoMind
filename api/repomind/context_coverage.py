"""Read-only inspection of explicit prompt references against one verified preview.

Never search the original repository: even ambiguity counts and pin eligibility
are computed strictly from the post-exclusion graph. No receipt or prompt changes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel

from . import evidence, indexer
from .context_scope import MAX_PINNED_FILES, Prepared
from .evidence_map import LineCoverage

MAX_MENTIONS = 16
MAX_CANDIDATES = 5
Coverage = Literal["full", "partial", "none"]


class Candidate(BaseModel):
    path: str
    symbol: str | None
    start: int
    end: int
    planning: Coverage
    reserved: Coverage
    pinned: bool
    can_pin: bool


class Item(BaseModel):
    mention: str
    kind: Literal["path", "symbol"]
    state: Literal["missing", "ambiguous", "unique"]
    total: int
    candidates: list[Candidate]


class Report(BaseModel):
    digest: str
    omitted: int
    items: list[Item]


# Treat quoted strings as single references. Avoid splitting an unknown path
# into separate guesses about its basename, directory, or implementation.
_TOKEN = re.compile(r"`([^`\r\n]+)`|[A-Za-z0-9_$./\\-]+")
_CAMEL = re.compile(r"[a-z][A-Z]|[A-Z]{2}[a-z]")
_CALL = re.compile(r"\s*\(")


def mentions(prompt):
    """Extract explicit references, not fuzzy matches or inferred dependencies."""
    ordered = {}
    for match in _TOKEN.finditer(prompt):
        quoted = match[1] is not None
        name = match[1].strip() if quoted else match[0].rstrip(".")
        if name.endswith("()"):
            name = name[:-2]
        if not name or name.isdecimal():
            continue
        path = name.replace("\\", "/")
        rooted = path.startswith("./")
        if rooted:
            path = path[2:]
        if rooted or "/" in path or PurePosixPath(path).suffix.lower() in indexer._LANGUAGES:
            if not path or any(part in ("", ".", "..") for part in path.split("/")):
                continue
            kind, key = "path", "./" + path if rooted and "/" not in path else path
        else:
            if not all(part.replace("$", "_").isidentifier() for part in name.split(".")):
                continue
            if not (
                quoted
                or "." in name
                or "_" in name
                or _CAMEL.search(name)
                or _CALL.match(prompt, match.end())
            ):
                continue
            kind, key = "symbol", name
        ordered.setdefault((kind, key), name)
    return ordered


def locations(graph):
    paths = defaultdict(list)
    symbols = defaultdict(list)
    grouped = defaultdict(list)
    available = set()
    for chunk in graph["chunks"]:
        path = chunk["path"]
        available.add(path)
        name = chunk["symbol"]
        if name != PurePosixPath(path).name:
            grouped[path, name].append((chunk["start"], chunk["end"]))
    for row in graph["files"]:
        path = row["path"]
        ranges = [(1, row["lines"])] if row["lines"] else []
        paths[PurePosixPath(path).name].append((path, None, ranges))
        # A ./ prefix distinguishes a repository root file from basename lookup.
        paths[path if "/" in path else "./" + path].append((path, None, ranges))
    for (path, name), ranges in sorted(grouped.items()):
        entry = (path, name, ranges)
        symbols[name].append(entry)
        if "." in name:
            symbols[name.rsplit(".", 1)[1]].append(entry)
    return {"path": paths, "symbol": symbols}, available


def resolved(inventory, references):
    """One matching order and cap for previews and verified historical requests."""
    for (kind, key), raw in list(references.items())[:MAX_MENTIONS]:
        matches = inventory[kind].get(key, [])
        yield (
            dict(
                mention=raw,
                kind=kind,
                state="missing" if not matches else "unique" if len(matches) == 1 else "ambiguous",
                total=len(matches),
            ),
            matches[:MAX_CANDIDATES],
        )


def report(prepared: Prepared, prompt: str):
    preview = prepared.preview
    references = mentions(prompt)
    output = Report(
        digest=preview["digest"], omitted=max(0, len(references) - MAX_MENTIONS), items=[]
    )
    if not references:
        return output
    inventory, available = locations(prepared.graph)
    pins = preview.get("pinned_paths", [])
    reserved = {r["path"]: r["text"] for r in preview.get("pinned_windows", [])}
    plans = defaultdict(list)
    windows = defaultdict(list)
    for span in evidence.planning(prepared.files, preview["evidence"], pins):
        plans[span["path"]].append(span)
    for span in evidence.editing(
        prepared.files, prepared.refs, reserved, pins, preview.get("pinned_windows", ())
    ):
        windows[span["path"]].append(span)
    # Reuse the same verified character ranges for all names in a file.
    spans = {}
    for item, matches in resolved(inventory, references):
        candidates = []
        for path, symbol, ranges in matches:
            if path not in spans:
                spans[path] = LineCoverage(prepared.files[path], plans[path], windows[path])
            planning, editing = spans[path].measure(ranges)
            candidates.append(
                Candidate(
                    path=path,
                    symbol=symbol,
                    start=ranges[0][0] if ranges else 0,
                    end=ranges[-1][1] if ranges else 0,
                    planning=planning,
                    reserved=editing,
                    pinned=path in pins,
                    can_pin=path in available and path not in pins and len(pins) < MAX_PINNED_FILES,
                )
            )
        output.items.append(Item(**item, candidates=candidates))
    return output
