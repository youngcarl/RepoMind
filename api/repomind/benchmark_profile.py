"""Versioned comparison profile. Uses the public task only, never a grading fixture."""

from hashlib import sha256

PROFILE = "matrix-v1"
MODELS = ("gpt-4.1-mini", "gpt-5.4")

_GUIDANCE = (
    " Change exactly ONE existing implementation file; leave tests untouched. "
    "During planning, write a compact behavior matrix in the plan steps: express concrete "
    "input -> expected output examples from this request, including a combined case, "
    "a boundary, and one behavior which must stay unchanged. Identify the shared entry "
    "points and branches to check. Do not invent requirements. "
    "In the edit, prefer the smallest change to existing control flow. Test your proposal "
    "mentally against every example AND the original request; check ordering, bounds, "
    "return types, exception hierarchy and non-default modes. Prefer existing abstractions. "
    "Preserve original language and style in code. Copy short unique before anchors "
    "exactly (1-3 lines where possible); do not reconstruct source from memory. "
    "If repairing, recheck the original sources, identify which requirement was missed "
    "and replace the entire proposal. Do not claim tests ran."
)


def make_prompt(question: str) -> str:
    text = question + _GUIDANCE
    if len(text) > 1500:
        raise ValueError("profile prompt over budget")
    return text


def profile_digest(question: str) -> str:
    return sha256(make_prompt(question).encode()).hexdigest()


def anchor_hint(files, snippets, edits):
    """Point at an invalid replacement, not privileged source text or verifier output."""
    for number, edit in enumerate(edits, start=1):
        path, before = edit["path"], edit["before"]
        if not before or before not in snippets[path]:
            issue = "is missing from the supplied source window"
        else:
            source = files[path]
            first = source.find(before)
            if first < 0:
                issue = "does not match the original"
            elif source.find(before, first + 1) >= 0:
                issue = "is ambiguous in the original"
            else:
                continue
        return (
            f"Edit #{number}: before {issue}. Use a short distinctive literal anchor "
            "from the ORIGINAL supplied source, including whitespace and quotes. "
            "Resubmit all required edits. Never edit a previous replacement."
        )
    return ""
