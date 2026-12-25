"""A reviewer with a single unlabeled patch. Never accept grading evidence as input."""

import re
from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field

from . import indexer, wire
from .contract_rules import fingerprint

PROMPT = """
Independently review ONE proposed patch. It may be excellent or wrong. You have
the original implementation excerpts and an issue, NOT a known solution.
Do not simply turn the proposed patch into its own specification. Look at the exact
changed conditions. Find the smallest counterexamples that would pass on a careful
maintainer's implementation but fail here. Derive each expected outcome from the
surrounding public API, a working peer or a demonstrated caller. Do not assert the
private implementation, invent a new function, guess current-version-only features,
or reject a correct alternative merely because it differs from your own style.

Return four independent small Python programs (3-10 lines each), each ending with
a top-level assert depending on the result of a real project call. Import directly
from this repository; sys.path is already set. No mocks, test modules, path setup,
dunders, reflection, getattr, open, sys, os, subprocess, network, shell, filesystem,
pytest, unittest, wildcard import, broad catches, clocks, random values, prose or
comments. Use memory buffers and catch only specific expected exceptions. Each
program runs separately. Don't reimplement the fix or copy patch logic into assertions.
overreach: a plausible valid pre-existing input affected unintentionally by THIS patch.
Find a concrete case along a newly changed branch that should retain the old behavior.
omission: identify one branch the patch completely MISSED. Test an input that
requires a different behavior there. Check the precise caller-level observable.
alternative: the strongest competing maintainer policy. Would adjacent code reject
this rather than support it, keep a public default or normalize differently? Test one
such credible competing implication with an independent oracle.
interaction: compose the change with a second option, data item, pass or consumer.
Check what the patch may lose or alter, such as an exact type, ordering, untouched
bytes, conflicting key, return status, warning, side effect, error or metadata.

A changed result on the issue's intended domain is NOT a regression. In particular,
do not encode the bug or presume every existing output was contractual. Prefer
metamorphic comparisons against a working sibling constructed with different
syntax to guessed output literals. Check the sibling actually works. The overreach
control must be OUTSIDE the requested change. For interaction use a distinct
real caller or second pass, not a variation of the same expectation. If no defect
is evident, supply valid controls which a good patch should pass.
"""


class Critique(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    overreach: str = Field(min_length=1, max_length=1200)
    omission: str = Field(min_length=1, max_length=1200)
    alternative: str = Field(min_length=1, max_length=1200)
    interaction: str = Field(min_length=1, max_length=1200)


def payload(question, path, source, patch):
    if (
        not indexer.is_safe_path(path)
        or not path.endswith(".py")
        or not patch.startswith("--- a/" + path + "\n+++ b/" + path + "\n")
    ):
        raise ValueError("mismatched source")
    centers = [int(i) for i in re.findall(r"^@@ -(\d+)", patch, re.M)]
    if not centers:
        raise ValueError("missing hunk")
    lines = source.splitlines()
    allowed = set(range(min(len(lines), 28)))
    for line in centers[:6]:
        allowed.update(range(max(0, line - 27), min(len(lines), line + 28)))
    snippet = "\n".join(f"{i + 1}: {lines[i]}" for i in sorted(allowed))[:9300]
    request = dict(question=question, path=path, original=snippet, proposal=patch)
    if (
        any(indexer.is_sensitive(s) or indexer.has_unsafe_controls(s) for s in request.values())
        or len(wire.encode(request)) > wire.LIMIT
    ):
        raise ValueError("unapproved review input")
    return request


def seal(response):
    entries = []
    for s in response.model_dump().values():
        if indexer.is_sensitive(s) or len(s.encode()) > 4096:
            raise ValueError("cannot export")
        entries.append(dict(source=s, sha256=sha256(s.encode()).hexdigest()))
    return entries


def programs(entries):
    if len(entries) != 4:
        raise ValueError("wrong probe count")
    seen = set()
    tests = []
    for p in entries:
        src = p["source"]
        if sha256(src.encode()).hexdigest() != p["sha256"]:
            raise ValueError("probe changed")
        shape = fingerprint(src)
        tests.append(src if shape and shape not in seen else "")
        seen.add(shape)
    return tuple(tests)
