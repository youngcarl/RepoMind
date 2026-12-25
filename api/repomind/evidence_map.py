"""Map original-text evidence to canonical diff hunks without retaining source excerpts."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict, deque
from hashlib import sha256
from itertools import accumulate

from . import sandbox


def _position(source: str, index: int) -> tuple[int, int]:
    """One-based line and column of this code point. LF belongs to the line it ends."""
    return source.count("\n", 0, index) + 1, index - source.rfind("\n", 0, index)


def span(path: str, source: str, offset: int, text: str, pinned: bool = False) -> dict:
    """Describe a verified source slice with inclusive human-readable endpoints."""
    if (
        not isinstance(path, str)
        or not isinstance(source, str)
        or not isinstance(text, str)
        or type(offset) is not int
        or type(pinned) is not bool
        or not 0 <= offset <= len(source)
        or not source.startswith(text, offset)
    ):
        raise ValueError("证据片段与原文位置不一致")
    start = end = start_column = end_column = 0
    if text:
        start, start_column = _position(source, offset)
        end, end_column = _position(source, offset + len(text) - 1)
    return dict(
        path=path,
        start=start,
        end=end,
        start_column=start_column,
        end_column=end_column,
        characters=len(text),
        sha256=sha256(text.encode("utf-8")).hexdigest(),
        pinned=pinned,
    )


def _by_path(spans: list[dict]) -> dict[str, list[dict]]:
    grouped = defaultdict(list)
    for item in spans:
        grouped[item["path"]].append(item)
    return grouped


class _Union:
    """Sorted disjoint half-open intervals, joined across overlaps and touching edges."""

    def __init__(self, offsets: list[int], spans: list[dict]):
        ranges = []
        for item in spans:
            if not item["characters"]:
                # Only an empty file has a unique insertion boundary for an empty span.
                if offsets[-1] == 0:
                    ranges.append((0, 0))
                continue
            left = offsets[item["start"] - 1] + item["start_column"] - 1
            ranges.append((left, left + item["characters"]))
        self.starts: list[int] = []
        self.ends: list[int] = []
        for left, right in sorted(ranges):
            if self.ends and self.ends[-1] >= left:
                self.ends[-1] = max(self.ends[-1], right)
            else:
                self.starts.append(left)
                self.ends.append(right)

    def coverage(self, requested: list[tuple[int, int]]) -> str:
        """A point is covered on either boundary. Text requires actual shared characters."""
        complete, touched = True, False
        for left, right in requested:
            i = bisect_right(self.starts, left) - 1
            if i >= 0 and self.ends[i] >= right:
                touched = True
                continue
            complete = False
            if (i >= 0 and self.ends[i] > left) or (
                i + 1 < len(self.starts) and self.starts[i + 1] < right
            ):
                touched = True
        if not touched:
            return "none"
        return "full" if complete else "partial"


class LineCoverage:
    """Compare ranges of source lines against exact (possibly mid-line) preview slices."""

    def __init__(self, source, *stages):
        self.lines = source.splitlines(keepends=True)
        self.offsets = list(accumulate(map(len, self.lines), initial=0))
        self.stages = [_Union(self.offsets, spans) for spans in stages]

    def measure(self, ranges):
        # Planner snippets omit their terminal LF. Test actual content, not
        # separators between adjacent chunks or nominal line counts.
        wanted = []
        for start, end in ranges:
            for i in range(start - 1, end):
                left = self.offsets[i]
                right = self.offsets[i + 1] - int(self.lines[i].endswith("\n"))
                if right > left:
                    wanted.append((left, right))
        return tuple(stage.coverage(wanted) for stage in self.stages)


class TouchIndex:
    """Index actual edits by baseline line, not by the hunk's context envelope."""

    def __init__(self):
        self.files = defaultdict(list)
        self.removed = defaultdict(dict)
        self.inserted = defaultdict(dict)

    def record(self, path, index, deletions, insertions):
        self.files[path].append(index)
        for line in deletions:
            self.removed[path][line] = index
        for cursor in insertions:
            self.inserted[path][cursor] = index

    def matches(self, path, symbol, ranges):
        if symbol is None:
            return self.files.get(path, [])
        removed = self.removed.get(path, {})
        inserted = self.inserted.get(path, {})
        hits = set()
        # Insertion belongs to a symbol only when both adjacent baseline
        # lines belong to it. Include contiguous chunk seams but not gaps.
        previous = None
        for start, end in sorted(ranges):
            for line in range(start, end + 1):
                if line in removed:
                    hits.add(removed[line])
                if previous == line - 1 and previous in inserted:
                    hits.add(inserted[previous])
                previous = line
        return sorted(hits)


def _changes(rows: deque[str], offsets: list[int], old: int, before: int, after: int):
    """Consume by declared counts, never by searching bodies for header-shaped lines."""
    if old + before >= len(offsets):
        raise ValueError("区块超出基线范围")
    removed, points = [], []
    added = 0
    deletions, insertions = [], []
    replacing = False
    while before or after:
        prefix = rows.popleft()[0]
        if rows and rows[0] == sandbox._NO_LF:
            rows.popleft()
        if prefix == " ":
            replacing = False
        if prefix == "+":
            if not replacing and (not insertions or insertions[-1] != old):
                insertions.append(old)
            added += 1
            point = (offsets[old], offsets[old])
            if not points or point != points[-1]:
                points.append(point)
        if prefix == "-":
            replacing = True
            deletions.append(old + 1)
            removed.append((offsets[old], offsets[old + 1]))
        if prefix != "+":
            old += 1
            before -= 1
        if prefix != "-":
            after -= 1
    return removed, points, added, deletions, insertions


def hunks(
    base: dict[str, str],
    patch: str,
    windows: list[dict],
    retrieval: list[dict],
    *,
    touches: TouchIndex | None = None,
) -> list[dict]:
    """Summarize an already materialized patch against trusted spans from the same base.

    Validate framing independently. Index each touched file only once; all hunk lookups
    use the original snapshot offsets, never result text or unchanged context rows.
    Replacements measure deleted text including LF. Only a pure insertion measures
    cursor positions, each of which may land on either edge of an evidence window.
    """
    paths = sandbox.changed_paths(patch)
    edits, refs = _by_path(windows), _by_path(retrieval)
    rows = deque(patch[:-1].split("\n"))
    result = []
    for path in paths:
        if path not in base:
            raise ValueError("区块文件不在基线快照中")
        rows.popleft()
        rows.popleft()
        offsets = list(accumulate(map(len, sandbox._lines(base[path])), initial=0))
        edit_union, ref_union = _Union(offsets, edits[path]), _Union(offsets, refs[path])
        index = 0
        while rows and rows[0].startswith("@@"):
            index += 1
            header = sandbox._HUNK.fullmatch(rows.popleft())
            old, before = sandbox._hunk_range(header[1], header[2])
            new, after = sandbox._hunk_range(header[3], header[4])
            removed, points, added, deleted, inserted = _changes(rows, offsets, old, before, after)
            if touches is not None:
                touches.record(path, index, deleted, inserted)
            requested = removed or points
            result.append(
                dict(
                    path=path,
                    index=index,
                    base_start=old + 1,
                    base_lines=before,
                    result_start=new + 1,
                    result_lines=after,
                    removed=len(removed),
                    added=added,
                    edit_coverage=edit_union.coverage(requested),
                    retrieval_coverage=ref_union.coverage(requested),
                    insert_only=not removed,
                )
            )
    return result
