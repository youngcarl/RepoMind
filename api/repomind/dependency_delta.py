"""Structural changes between two frozen import graphs. No repository code execution."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from math import comb
from typing import TypedDict

from . import comparison
from .impact import Edge
from .indexer import MAX_FILES, MAX_IMPORTS_PER_FILE
from .snapshots import Snapshot, digest

EDGE_LIMIT = 40
CYCLE_LIMIT = 8


class Cycle(TypedDict):
    loop: list[str]
    size: int
    pairs: int


class Delta(TypedDict):
    edge_count: int
    edges: list[Edge]
    pair_count: int
    group_count: int
    cycles: list[Cycle]


@dataclass(frozen=True)
class Graph:
    edges: set[tuple[str, str]]
    adjacent: dict[str, list[str]]
    group: dict[str, str]
    components: list[list[str]]


def _components(forward, reverse):
    """Iterative Kosaraju; vertices in a component share its least path as identity."""
    seen = set()
    finished = []
    for start in forward:
        if start in seen:
            continue
        stack = [(start, False)]
        while stack:
            node, returning = stack.pop()
            if returning:
                finished.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((v, False) for v in forward[node] if v not in seen)
    seen.clear()
    groups = []
    for root in reversed(finished):
        if root in seen:
            continue
        seen.add(root)
        todo = [root]
        members = []
        while todo:
            node = todo.pop()
            members.append(node)
            for prev in reverse[node]:
                if prev not in seen:
                    seen.add(prev)
                    todo.append(prev)
        groups.append(sorted(members))
    return groups


def graph(snapshot: Snapshot) -> Graph:
    """Validate stored identities and graph framing, retaining the original index version."""
    files = snapshot.files
    if (
        not isinstance(files, dict)
        or not 1 <= len(files) <= MAX_FILES
        or any(not isinstance(p, str) or not p or not isinstance(s, str) for p, s in files.items())
        or digest(files) != snapshot.revision
    ):
        raise ValueError("invalid snapshot")
    forward, reverse, edges = adjacency(snapshot.graph["files"], snapshot.graph["edges"])
    if forward.keys() != files.keys():
        raise ValueError("invalid graph")
    for neighbors in forward.values():
        neighbors.sort()
    components = _components(forward, reverse)
    return Graph(edges, forward, {p: group[0] for group in components for p in group}, components)


def adjacency(meta, raw):
    """Validate projected file/edge records without fetching source or ranking chunks."""
    if not isinstance(meta, list) or not 1 <= len(meta) <= MAX_FILES:
        raise ValueError("invalid file list")
    files = {entry["path"] for entry in meta}
    if (
        len(meta) != len(files)
        or any(not isinstance(p, str) or not p for p in files)
        or not isinstance(raw, list)
        or len(raw) > len(files) * MAX_IMPORTS_PER_FILE
    ):
        raise ValueError("invalid graph")
    forward = {p: [] for p in sorted(files)}
    reverse = {p: [] for p in forward}
    edges = set()
    for item in raw:
        src, dst = item["source"], item["target"]
        if (
            src not in files
            or dst not in files
            or src == dst
            or (src, dst) in edges
            or len(forward[src]) >= MAX_IMPORTS_PER_FILE
        ):
            raise ValueError("invalid import")
        forward[src].append(dst)
        reverse[dst].append(src)
        edges.add((src, dst))
    return forward, reverse, edges


def _witness(current: Graph, edge: tuple[str, str]) -> list[str]:
    """One changed edge followed by the shortest return route inside its component."""
    source, target = edge
    todo = deque([target])
    parent = {target: None}
    while todo:
        node = todo.popleft()
        if node == source:
            route = [source]
            while parent[node] is not None:
                node = parent[node]
                route.append(node)
            return [source, *reversed(route)]
        for other in current.adjacent[node]:
            if current.group[other] == current.group[source] and other not in parent:
                parent[other] = node
                todo.append(other)
    raise ValueError("missing return path")


def difference(current: Graph, other: Graph, aliases: dict[str, str]) -> Delta:
    # Map only for comparison. Edge labels and witnesses must remain navigable
    # in the selected snapshot. Aliases cover strictly one-sided, unique moves.
    names = {p: aliases.get(p, p) for p in current.group}
    # A file absent on the other side is its own singleton, not a common
    # null group. Its path cannot collide with a component of existing files.
    old = {p: other.group.get(name, name) for p, name in names.items()}
    changes = sorted((a, b) for a, b in current.edges if (names[a], names[b]) not in other.edges)
    seeds = {}
    for a, b in changes:
        if current.group[a] == current.group[b] and old[a] != old[b]:
            seeds.setdefault(current.group[a], (a, b))
    summary = []
    for members in current.components:
        if len(members) < 2:
            continue
        # Count pairs without expanding quadratic equivalence relations.
        sizes = Counter(old[p] for p in members)
        count = comb(len(members), 2) - sum(comb(n, 2) for n in sizes.values())
        if count:
            # The previous condensation was acyclic. At least one edge
            # connecting distinct old components must therefore have changed.
            summary.append((count, members[0], len(members)))
    summary.sort(key=lambda row: (-row[0], row[1]))
    return Delta(
        edge_count=len(changes),
        edges=[Edge(source=a, target=b) for a, b in changes[:EDGE_LIMIT]],
        pair_count=sum(n for n, _, _ in summary),
        group_count=len(summary),
        cycles=[
            Cycle(loop=_witness(current, seeds[first]), size=size, pairs=n)
            for n, first, size in summary[:CYCLE_LIMIT]
        ],
    )


def compare(base: Snapshot, head: Snapshot) -> dict:
    before, after = graph(base), graph(head)
    moved = comparison._renames(base.files, head.files)
    return {
        "base": comparison._identity(base),
        "head": comparison._identity(head),
        "renamed": len(moved),
        "added": difference(after, before, moved),
        "removed": difference(before, after, {old: new for new, old in moved.items()}),
    }
