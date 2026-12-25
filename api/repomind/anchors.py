"""Review anchors for RepoMind's validated existing-file unified diffs."""

from collections import deque

from .sandbox import _HUNK, _NO_LF, _hunk_range, changed_paths


def changed_lines(patch: str) -> set[tuple[str, str, int]]:
    """Return (path, side, 1-based line) for deletion/addition rows only.

    Validate the entire bounded patch first, including path identity, EOF markers,
    hunk totals and non-overlap. This checks framing, not whether a particular
    source snapshot matches the patch. Never publish anchors from a valid prefix.
    """
    paths = changed_paths(patch)
    rows = deque(patch[:-1].split("\n"))
    anchors: set[tuple[str, str, int]] = set()
    for path in paths:
        # Only consume file headers at a validated file boundary. In a hunk,
        # even "--- a/..." and "+++ b/..." are ordinary source lines.
        rows.popleft()
        rows.popleft()
        while rows and rows[0].startswith("@@"):
            header = _HUNK.fullmatch(rows.popleft())
            if not header:
                raise ValueError("补丁区块头无效")
            old, old_count = _hunk_range(header[1], header[2])
            new, new_count = _hunk_range(header[3], header[4])
            old_end, new_end = old + old_count, new + new_count
            while old < old_end or new < new_end:
                prefix = rows.popleft()[0]
                if prefix == "-":
                    old += 1
                    anchors.add((path, "old", old))
                elif prefix == "+":
                    new += 1
                    anchors.add((path, "new", new))
                else:  # Context counts on both sides but is not reviewable.
                    old += 1
                    new += 1
                if rows and rows[0] == _NO_LF:
                    rows.popleft()

    if rows or not anchors:
        raise ValueError("补丁不包含可验证的变更行")
    return anchors
