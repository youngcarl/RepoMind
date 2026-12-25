"""Deterministic reverse-import analysis on one immutable repository snapshot.

Edges are importer → imported file. An affected chain must read in that same direction;
reversing edges for the traversal must never reverse the evidence presented to reviewers.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import TypedDict

INDEXED_LANGUAGES = frozenset({"Python", "JavaScript", "TypeScript", "Vue", "Svelte"})


class Affected(TypedDict):
    path: str
    distance: int
    chain: list[str]
    is_test: bool


class Edge(TypedDict):
    source: str
    target: str


class Impact(TypedDict):
    roots: list[str]
    affected: list[Affected]
    dependencies: list[Edge]
    tests: list[str]
    unsupported: list[str]


def is_test_file(path: str) -> bool:
    """Conservative candidate names; this is not runtime test discovery."""
    p = PurePosixPath(path.lower())
    if p.stem in {"__init__", "conftest", "setup", "setupfiles"}:
        return False
    if p.suffix not in {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".mts",
        ".cts",
        ".mjs",
        ".cjs",
        ".vue",
        ".svelte",
    }:
        return False
    if p.name.endswith((".d.ts", ".d.mts", ".d.cts")):
        return False
    if p.stem.startswith("test_") or p.stem.endswith(("_test", ".test", ".spec")):
        return True
    return not {"test", "tests", "__tests__", "spec", "specs"}.isdisjoint(p.parts[:-1])


def analyze(graph: dict, paths: Iterable[str]) -> Impact:
    """Return a shortest dependency witness per importer, never a list of all walks.

    Multi-source BFS avoids exponential expansion in dense/cyclic graphs. Equal-length
    ties are resolved by sorted roots and adjacency, independent of ZIP entry order.
    """
    languages = {row["path"]: row["language"] for row in graph["files"]}
    roots = sorted(set(paths))
    chosen = set(roots)
    if not roots or not chosen.issubset(languages):
        raise ValueError("所选文件不在该仓库快照中")

    incoming: dict[str, set[str]] = defaultdict(set)
    direct: set[tuple[str, str]] = set()
    for edge in graph["edges"]:
        src, dst = edge["source"], edge["target"]
        if src not in languages or dst not in languages or src == dst:
            continue
        incoming[dst].add(src)
        if src in chosen:
            direct.add((src, dst))

    queue = deque(roots)
    successor: dict[str, str | None] = dict.fromkeys(roots)
    while queue:
        current = queue.popleft()
        for importer in sorted(incoming.get(current, ())):
            if importer not in successor:
                successor[importer] = current
                queue.append(importer)

    affected: list[Affected] = []
    for path in successor.keys() - chosen:
        chain = [path]
        while (target := successor[chain[-1]]) is not None:
            chain.append(target)
        affected.append(
            {
                "path": path,
                "distance": len(chain) - 1,
                "chain": chain,
                "is_test": is_test_file(path),
            }
        )
    affected.sort(key=lambda row: (row["distance"], row["path"]))
    tests = [path for path in roots if is_test_file(path)]
    tests.extend(row["path"] for row in affected if row["is_test"])
    return {
        "roots": roots,
        "affected": affected,
        "dependencies": [{"source": src, "target": dst} for src, dst in sorted(direct)],
        "tests": tests,
        "unsupported": [p for p in roots if languages[p] not in INDEXED_LANGUAGES],
    }


def planning_hints(graph: dict, evidence: list[dict]) -> dict:
    """Prioritize candidate tests even if they sort beyond the planner's inventory budget.

    Reference only names within the disclosed inventory and do not expand source snippets.
    """
    ranked = list(dict.fromkeys(ref["path"] for ref in evidence))
    files = sorted(item["path"] for item in graph["files"])
    if not ranked:
        return {"inventory": files[:100], "candidate_tests": [], "import_edges": []}
    roots = [path for path in ranked if not is_test_file(path)] or ranked
    result = analyze(graph, roots)
    candidates = result["tests"][:6]
    # The first hop in each witness is an actual importer -> imported relationship.
    pairs = [(r["path"], r["chain"][1]) for r in result["affected"]]
    pairs.extend((e["source"], e["target"]) for e in result["dependencies"])
    pairs = pairs[:12]
    neighbors = [path for pair in pairs for path in pair]
    inventory = list(dict.fromkeys([*ranked, *candidates, *neighbors, *files]))[:100]
    return {
        "inventory": inventory,
        "candidate_tests": [p for p in candidates if p in inventory],
        "import_edges": [[src, dst] for src, dst in pairs if src in inventory and dst in inventory],
    }


def for_patch(graph: dict, patch: str) -> Impact:
    from .sandbox import changed_paths

    return analyze(graph, changed_paths(patch))


def review_notes(result: Impact) -> str:
    """Keep PR text readable for larger repos; full paths live in verification.json."""
    rows = result["affected"]
    direct = sum(row["distance"] == 1 for row in rows)
    tests = result["tests"]
    lines = [
        f"变更 {len(result['roots'])} 个文件；直接引用方 {direct} 个；间接引用方 {len(rows) - direct} 个。",
        "基于基线静态导入关系，不代表运行时调用或测试已执行。",
    ]
    if result["unsupported"]:
        lines.append("未覆盖导入解析：" + "、".join(result["unsupported"]))
    if rows:
        lines.append("引用路径（引用方 → 被引用文件）：")
        for item in rows[:8]:
            chain = item["chain"]
            if len(chain) > 5:
                chain = [*chain[:2], "…", *chain[-2:]]
            lines.append(" → ".join(chain))
    if tests:
        lines.append("建议复核的测试文件：" + "、".join(tests[:8]))
    else:
        lines.append("未定位到候选测试，请人工检查覆盖范围。")
    if len(rows) > 8 or len(tests) > 8:
        lines.append("这里只列前 8 项，完整数据见 verification.json 的 impact 字段。")
    return "\n".join(lines)
