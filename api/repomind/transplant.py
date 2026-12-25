"""Dry-run an approved change against a different snapshot. No fuzz, writes or execution."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from . import materialize, sandbox
from .snapshots import digest


@dataclass(frozen=True)
class Hunk:
    old: int
    new: int
    before: list[str]
    after: list[str]


@dataclass
class Match:
    hunk: Hunk
    status: str
    at: int | None = None

    def evidence(self):
        return dict(
            base_line=self.hunk.old + 1,
            target_line=None if self.at is None else self.at + 1,
            before_lines=len(self.hunk.before),
            after_lines=len(self.hunk.after),
            status=self.status,
        )


def _groups(base, result, patch):
    # Only called after materialize.apply_patch verified the canonical patch.
    # Reuse its framing rules: header-like content and missing final LF are data.
    rows = deque(patch[:-1].split("\n"))
    while rows:
        path = rows.popleft()[6:].removesuffix("\t")
        rows.popleft()
        old = sandbox._lines(base[path])
        new = sandbox._lines(result[path])
        previous = (0, 0)
        group = []
        while rows and rows[0].startswith("@@"):
            header = sandbox._HUNK.fullmatch(rows[0])
            i, _ = sandbox._hunk_range(header[1], header[2])
            j, _ = sandbox._hunk_range(header[3], header[4])
            previous = sandbox._read_hunk(rows, previous)
            group.append(Hunk(i, j, old[i : previous[0]], new[j : previous[1]]))
        yield path, group


class LineIndex:
    """One code point per distinct line, including its LF. Offsets are line numbers."""

    def __init__(self, lines):
        self.symbols: dict[str, str] = {}
        self.sequence = self.encode(lines)

    def encode(self, lines):
        return "".join(self.symbols.setdefault(line, chr(len(self.symbols))) for line in lines)

    def locate(self, hunk):
        # An empty image gives no anchor; a second occurrence, even overlapping,
        # or both images being present rules out an unambiguous decision.
        if not hunk.before or not hunk.after:
            return Match(hunk, "changed")
        positions = []
        for image in (hunk.before, hunk.after):
            token = self.encode(image)
            pos = self.sequence.find(token)
            if pos >= 0 and self.sequence.find(token, pos + 1) >= 0:
                return Match(hunk, "ambiguous")
            positions.append(pos)
        before, after = positions
        if after >= 0:
            if before >= 0:
                return Match(hunk, "ambiguous")
            return Match(hunk, "already_applied", after)
        if before < 0 or (
            not hunk.after[-1].endswith("\n") and before + len(hunk.before) != len(self.sequence)
        ):
            # A missing final LF must never join a following line.
            return Match(hunk, "changed")
        return Match(hunk, "exact" if before == hunk.old else "relocated", before)


def _check_order(matches: list[Match]):
    # Mark *both* sides of every inversion or overlap (including post-images).
    # Coordinates here always refer to the untouched target, not a partial edit.
    spans = [
        (m, m.at, m.at + len(m.hunk.after if m.status == "already_applied" else m.hunk.before))
        for m in matches
        if m.at is not None
    ]
    end = 0
    for m, left, right in spans:
        if left < end:
            m.status = "overlap"
        end = max(end, right)
    start = sandbox.MAX_FILE_LINES
    for m, left, right in reversed(spans):
        if right > start:
            m.status = "overlap"
        start = min(start, left)


def _file(hunks, base, approved, target):
    if target is None:
        return "missing", [Match(h, "missing") for h in hunks], None
    if target == base:
        return "exact", [Match(h, "exact", h.old) for h in hunks], approved
    if target == approved:
        return "already_applied", [Match(h, "already_applied", h.new) for h in hunks], target

    lines = sandbox._lines(target)
    index = LineIndex(lines)
    matches = [index.locate(h) for h in hunks]
    _check_order(matches)
    if any(m.at is None or m.status == "overlap" for m in matches):
        return "conflict", matches, None
    if all(m.status == "already_applied" for m in matches):
        return "already_applied", matches, target

    # Copy unmodified spans, including any changes outside the approved hunks.
    out = []
    cursor = 0
    for m in matches:
        if m.status != "already_applied":
            out.extend(lines[cursor : m.at])
            out.extend(m.hunk.after)
            cursor = m.at + len(m.hunk.before)
    out.extend(lines[cursor:])
    return "relocated", matches, "".join(out)


def preview(base: dict[str, str], patch: str, target: dict[str, str]) -> dict:
    """An all-or-nothing preview. Only a ready result contains a patch and digest."""
    approved = materialize.apply_patch(base, patch)
    paths = set(sandbox.changed_paths(patch))
    materialize._check_snapshot(target, paths)
    candidate = dict(target)
    files = []
    for path, hunks in _groups(base, approved, patch):
        status, matches, text = _file(hunks, base[path], approved[path], target.get(path))
        files.append(dict(path=path, status=status, hunks=[m.evidence() for m in matches]))
        if text is not None:
            candidate[path] = text

    def report(status, reason=None, checks=None, diff="", result_revision=None):
        return dict(
            status=status,
            reason=reason,
            checks=checks or [],
            files=files,
            diff=diff,
            result_revision=result_revision,
        )

    if any(f["status"] in {"missing", "conflict"} for f in files):
        return report("conflict", "存在缺失文件或无法唯一定位的区块，未生成部分补丁。")
    if all(f["status"] == "already_applied" for f in files):
        return report("already_applied", "所有变更区块都已存在，无需重复应用。")

    checks = sandbox.verify(target, candidate, run_tests=False)
    if not checks or any(c["status"] not in {"passed", "skipped"} for c in checks):
        return report("blocked", "目标上的候选变更未通过静态检查。", checks)
    try:
        # Re-emit against the *target*, then verify the new patch independently.
        _, diff = sandbox._patch(target, candidate)
        if materialize.apply_patch(target, diff) != candidate:
            raise ValueError("replay mismatch")
    except (ValueError, RecursionError, OverflowError):
        return report("blocked", "目标结果超出快照限制，或无法按新补丁精确重建。", checks)
    return report("ready", checks=checks, diff=diff, result_revision=digest(candidate))
