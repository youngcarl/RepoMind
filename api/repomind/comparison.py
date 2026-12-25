"""Deterministic comparison of two immutable, normalized repository snapshots."""

from __future__ import annotations

import difflib
import io
import re
from collections import Counter
from typing import Literal, Protocol, TypedDict

from . import impact

MAX_FILE_BYTES = 128 * 1024
MAX_FILE_LINES = 8_000
MAX_DIFF_BYTES = 64 * 1024
MAX_DIFF_LINES = 2_000
MAX_LINE_PAIRS = 2_000_000
_CONTEXT = 3


class Snapshot(Protocol):
    id: str
    name: str
    revision: str
    files: dict[str, str]
    graph: dict


Kind = Literal["modified", "added", "deleted", "renamed"]


class Change(TypedDict):
    kind: Kind
    path: str
    old_path: str | None
    old_lines: int
    new_lines: int


def _identity(repo: Snapshot) -> dict:
    return {"id": repo.id, "name": repo.name, "revision": repo.revision}


def _line_count(source: str) -> int:
    return source.count("\n") + int(bool(source) and not source.endswith("\n"))


def _renames(left: dict[str, str], right: dict[str, str]) -> dict[str, str]:
    """Return new -> old. A duplicate anywhere, even unchanged, makes lineage uncertain."""
    old_counts = Counter(left.values())
    new_counts = Counter(right.values())
    unique = {left[p]: p for p in left.keys() - right.keys() if old_counts[left[p]] == 1}
    return {
        p: unique[right[p]]
        for p in right.keys() - left.keys()
        if new_counts[right[p]] == 1 and right[p] in unique
    }


def _changes(left: dict[str, str], right: dict[str, str]) -> list[Change]:
    moved = _renames(left, right)
    shared = left.keys() & right.keys()
    # Group order is the public presentation order, independent of archive ordering.
    groups: dict[Kind, set[str]] = {
        "modified": {p for p in shared if left[p] != right[p]},
        "added": right.keys() - shared - moved.keys(),
        "deleted": left.keys() - shared - set(moved.values()),
        "renamed": set(moved),
    }
    changes: list[Change] = []
    for kind, names in groups.items():
        for path in sorted(names):
            old_path = moved.get(path)
            changes.append(
                Change(
                    kind=kind,
                    path=path,
                    old_path=old_path,
                    old_lines=_line_count(left.get(old_path or path, "")),
                    new_lines=_line_count(right.get(path, "")),
                )
            )
    return changes


def compare(base: Snapshot, head: Snapshot) -> dict:
    changes = _changes(base.files, head.files)
    counts = dict.fromkeys(("added", "deleted", "modified", "renamed", "unchanged"), 0)
    for change in changes:
        counts[change["kind"]] += 1
    old_paths = [c["old_path"] or c["path"] for c in changes if c["kind"] != "added"]
    new_paths = [c["path"] for c in changes if c["kind"] != "deleted"]
    counts["unchanged"] = len(base.files) - len(old_paths)
    before = impact.analyze(base.graph, old_paths) if old_paths else None
    after = impact.analyze(head.graph, new_paths) if new_paths else None
    tests = sorted({p for view in (before, after) if view for p in view["tests"]})
    return {
        "base": _identity(base),
        "head": _identity(head),
        "counts": counts,
        "changes": changes,
        "before": before,
        "after": after,
        "tests": tests,
    }


def _window(old: list[str], new: list[str]) -> tuple[list[str], list[str], int]:
    """Trim equal outer lines *before* budgeting the potentially quadratic matcher."""
    overlap = min(len(old), len(new))
    prefix = suffix = 0
    while prefix < overlap and old[prefix] == new[prefix]:
        prefix += 1
    while suffix < overlap - prefix and old[-suffix - 1] == new[-suffix - 1]:
        suffix += 1
    start = max(0, prefix - _CONTEXT)
    trim = max(0, suffix - _CONTEXT)
    return old[start : len(old) - trim], new[start : len(new) - trim], start


def _result(diff: str = "", *, reason: str | None = None) -> dict:
    return {"diff": diff, "omitted": reason is not None, "reason": reason}


def file_diff(base: Snapshot, head: Snapshot, path: str) -> dict:
    """Render one complete diff or an explicit omission, never a partial patch."""
    old, new = base.files.get(path), head.files.get(path)
    if old == new:
        raise KeyError(path)
    if old is None or new is None:
        moved = _renames(base.files, head.files)
        if path in moved:
            return _result()
        if path in moved.values():
            raise KeyError(path)

    for text in (old, new):
        if text is None:
            continue
        if len(text) > MAX_FILE_BYTES or len(text.encode()) > MAX_FILE_BYTES:
            return _result(reason="单侧文件超过 128 KiB，已省略差异。")
        if _line_count(text) > MAX_FILE_LINES:
            return _result(reason="单侧文件超过 8,000 行，已省略差异。")

    if len(path) > 220 or any(ch in path for ch in "\r\n\t\x00"):
        return _result(reason="文件路径不适合统一差异格式，已省略预览。")

    # A TAB terminates filenames with spaces in traditional unified diffs.
    header = path + ("\t" if " " in path else "")
    source = "/dev/null" if old is None else f"a/{header}"
    target = "/dev/null" if new is None else f"b/{header}"
    if not old and not new:
        # No content hunk exists for an empty-file creation or deletion.
        mode = "new" if old is None else "deleted"
        return _result(
            f"diff --git a/{path} b/{path}\n{mode} file mode 100644\n--- {source}\n+++ {target}\n"
        )

    lines_a, lines_b, offset = _window(
        io.StringIO(old or "").readlines(), io.StringIO(new or "").readlines()
    )
    if len(lines_a) * len(lines_b) > MAX_LINE_PAIRS:
        return _result(reason="变更区间过大，超过行匹配预算，已省略差异。")

    output: list[str] = []
    size = written_lines = 0
    for line in difflib.unified_diff(lines_a, lines_b, source, target, n=_CONTEXT):
        if offset and line.startswith("@@ "):
            # Only the two range starts change. Counts and source text stay intact.
            line = re.sub(r"(?<=[+-])\d+", lambda m: str(int(m[0]) + offset), line)
        if not line.endswith("\n"):
            line += "\n\\ No newline at end of file\n"
        size += len(line.encode())
        written_lines += line.count("\n")
        if size > MAX_DIFF_BYTES or written_lines > MAX_DIFF_LINES:
            return _result(reason="差异超过 64 KiB 或 2,000 行，已省略完整预览。")
        output.append(line)
    return _result("".join(output))
