"""Bounded editing windows from the approved source only. Never a patch applier."""

import re
from bisect import bisect_left, bisect_right

from . import indexer

GAP = "\n# ... [RepoMind: omitted source lines; do not match across this gap] ...\n"
PROFILE = "grounded-v2"
CODES = ("anchor_miss", "anchor_ambiguous", "anchor_unchanged", "anchor_overlap")


def _clip(starts, position, amount, *, side=False):
    """Use source line boundaries, including complete decorators when possible."""
    left = max(0, min(starts[-1] - amount, position - amount // (2 if side else 3)))
    a = starts[bisect_left(starts, left)]
    b = starts[bisect_right(starts, a + amount) - 1]
    return a, b


def split_window(window, source, graph, refs, prompt, size):
    """Keep a main implementation and up to two distant definitions/uses in order."""
    path = window["path"]
    if len(source) <= size or GAP in source:
        return
    chunks = [x for x in graph["chunks"] if x["path"] == path]
    if not chunks:
        return
    lines = source.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    # The project-wide top eight can hide every use inside a large pinned file.
    local = indexer.search({path: source}, {"chunks": chunks, "edges": []}, prompt, limit=18)
    primary = next(r for r in refs if r["path"] == path)
    anchors = [starts[primary["start"] - 1]]
    heading = prompt.partition("\n")[0]
    focus = heading[7:].split() if heading.startswith("Focus: ") else []
    method = primary["symbol"].rsplit(".", 1)[-1]
    # A name may be implemented in several classes. Don't give the base class
    # the entire budget if a more specific implementation is also a hit.
    related = [r for r in local if r["symbol"].rsplit(".", 1)[-1] == method]
    hints = [r for r in chunks if r["symbol"].rsplit(".", 1)[-1] in focus and "." in r["symbol"]]
    # Keep nearby material together. Short modules need no fragmentation.
    for candidate in related + hints + local:
        pos = starts[candidate["start"] - 1]
        if all(abs(old - pos) > size * 0.39 for old in anchors):
            anchors.append(pos)
        if len(anchors) == 3:
            break
    if len(anchors) < 2:
        return
    usable = size - (len(anchors) - 1) * len(GAP)
    side = usable // (len(anchors) + 1)
    spans = [
        _clip(starts, anchor, side if i else usable - side * (len(anchors) - 1), side=bool(i))
        for i, anchor in enumerate(anchors)
    ]
    merged = []
    for a, b in sorted(spans):
        if b <= a:
            return
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    if len(merged) < 2:
        return
    text = GAP.join(source[a:b] for a, b in merged)
    if len(text) > size or not all(any(a <= p < b for a, b in merged) for p in anchors):
        return
    window.update(
        text=text,
        parts=merged,
        start=bisect_right(starts, merged[0][0]),
        end=bisect_left(starts, merged[-1][1]),
    )


def segments(source, text, parts):
    """Verify offsets, ordering and the join before reporting independent spans."""
    last = -1
    result = []
    for start, end in parts:
        if not last < start < end <= len(source):
            raise ValueError("invalid excerpt range")
        result.append((start, source[start:end]))
        last = end
    if len(result) not in (2, 3) or GAP.join(piece for _, piece in result) != text:
        raise ValueError("invalid excerpt content")
    return result


def anchor_problem(files, snippets, edits):
    """No fuzzy application: only offer a hint from text already shown to the editor."""
    used = {}
    for number, e in enumerate(edits, 1):
        path = e["path"]
        original = files[path]
        old = e["before"]
        text = snippets[path]
        start = original.find(old)
        if not old or not any(old in piece for piece in text.split(GAP)):
            code = "anchor_miss"
        elif original.find(old, start + 1) >= 0:
            code = "anchor_ambiguous"
        elif old == e["after"]:
            code = "anchor_unchanged"
        elif any(a < start + len(old) and b > start for a, b in used.get(path, ())):
            code = "anchor_overlap"
        else:
            used.setdefault(path, []).append((start, start + len(old)))
            continue
        # Never echo provider text or withheld material. The fragment must itself
        # be unique in the original; authoritative validation still runs separately.
        words = set(re.findall(r"[A-Za-z_]\w{3,}", old))
        options = []
        for part in text.split(GAP):
            for line in part.splitlines():
                if not 7 <= len(line) <= 165 or line.lstrip().startswith("#"):
                    continue
                k = len(words.intersection(re.findall(r"[A-Za-z_]\w{3,}", line)))
                if k:
                    options.append((k, line))
        hint = ""
        for _, line in sorted(options, key=lambda pair: -pair[0])[:8]:
            i = original.find(line)
            if i >= 0 and original.find(line, i + 1) < 0:
                hint = " Possible unique literal in the displayed file: " + repr(line)
                break
        return (
            f"{code}: edit #{number}. Use exact, changed, non-overlapping short originals. "
            "If a name repeats, include a distinctive adjacent line. Use only visible text; "
            "never replace a gap. Return all edits against original sources." + hint
        )
    return ""
