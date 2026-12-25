"""Summarise a rejected proposal, never read beyond already disclosed sources."""

from . import wire


def excerpt(text, limit):
    if len(text) <= limit:
        return text
    marker = "\n[...omitted...]\n"
    if limit < len(marker) + 2:
        return ""
    half = (limit - len(marker)) // 2
    return text[:half] + marker + text[-half:]


def alternatives(text, before):
    """A line pointer is advisory, not permission to apply an ambiguous edit."""
    lines = []
    start = 0
    for _ in range(6):
        pos = text.find(before, start)
        if pos < 0:
            break
        n = text.count("\n", 0, pos) + 1
        if n not in lines:
            lines.append(n)
        if len(lines) == 3:
            break
        start = pos + 1
    if len(lines) < 2:
        return ""
    return (
        "; visible matches at L"
        + ", L".join(map(str, lines))
        + "; include distinctive adjacent text"
    )


def enrich(payload, edits):
    """Keep complete anchors by referencing displayed lines; fit the escaped wire cap.

    The worker can see the original text verbatim, so pointers carry no new
    source. Hints refer to the displayed excerpt, not absolute file offsets.
    Never abbreviate the diagnostic itself, task, plan, or approved windows.
    """
    previous = payload.get("previous_edits", [])
    if not previous or len(previous) != len(edits):
        return payload
    hints = []
    for i, edit in enumerate(edits, 1):
        text = payload["sources"].get(edit["path"], "")
        before = edit["before"]
        pos = text.find(before)
        if not before or pos < 0 or text.find(before, pos + 1) >= 0:
            where = "no unique match" + (alternatives(text, before) if before else "")
        else:
            first = text.count("\n", 0, pos) + 1
            last = first + before.count("\n", 0, len(before) - 1)
            where = f"L{first}-{last}, col {pos - text.rfind(chr(10), 0, pos)}, {len(before)} chars"
        hints.append(f"#{i}: {where}; replacement {len(edit['after'])} chars")
    extra = "\nOriginal anchors in displayed sources (1-based): " + "; ".join(hints)
    hints = payload["diagnostic"] + extra

    def pack(cap, diagnostic):
        return {
            **payload,
            "diagnostic": diagnostic,
            "previous_edits": [
                {"path": e["path"], "after": excerpt(e["after"], cap)} for e in edits
            ],
        }

    for diagnostic in (hints, payload["diagnostic"]):
        if len(diagnostic) > wire.DIAGNOSTIC_LENGTH:
            continue
        for cap in (wire.AFTER_LENGTH, 512, 256, 128, 64):
            result = pack(cap, diagnostic)
            if len(wire.encode(result)) <= wire.LIMIT:
                return result
    return payload  # preserve existing over-budget stop; no partial source disclosure
