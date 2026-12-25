"""Select one proposal before asking the independent verifier anything.

Only bounded structural metadata is recorded, never rejected contents or test output.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from . import grounded, regression_risk, sandbox

_records = ContextVar("sol_screen_records", default=None)


@contextmanager
def observe(records):
    token = _records.set(records)
    try:
        yield
    finally:
        _records.reset(token)


def _assess(files, sources, proposal, prior, single):
    edits = [e.model_dump() for e in proposal.edits]
    paths = {e["path"] for e in edits}
    if not paths.issubset(sources):
        return dict(state="scope"), None
    if single and len(paths) != 1:
        return dict(state="multiple"), None
    if grounded.anchor_problem(files, sources, edits):
        return dict(state="anchor"), None
    try:
        updated, diff = sandbox.validate_edits(files, edits)
    except ValueError:
        return dict(state="invalid"), None
    checks = sandbox.verify(files, updated, run_tests=False)
    if any(c["status"] == "failed" for c in checks):
        return dict(state="static"), None
    score, signals = regression_risk.assess(sources, edits)
    return dict(
        state="repeat" if prior and prior == diff else "viable", risk=score, signals=list(signals)
    ), diff


def select(options, files, sources, *, prior="", single=False, trial=None):
    proposals = [options.primary]
    if options.alternative is not None:
        proposals.append(options.alternative)
    rows = []
    diffs = []
    for item in proposals:
        record, diff = _assess(files, sources, item, prior, single)
        if diff and diff in diffs:
            record = dict(state="duplicate")
        rows.append(record)
        diffs.append(diff)
    viable = [i for i, r in enumerate(rows) if r["state"] == "viable"]
    # If nothing is sound, still run the ordinary gate on one in-scope proposal
    # to obtain a precise repair diagnostic. No extra calls or oracle attempts.
    if not viable:
        selected = next(
            (i for i, r in enumerate(rows) if r["state"] == "repeat"),
            next((i for i, r in enumerate(rows) if r["state"] != "scope"), 0),
        )
        reason = "fallback"
    elif len(viable) == 2 and rows[1]["risk"] + 4 <= rows[0]["risk"]:
        selected, reason = 1, "risk"
    else:
        selected = viable[0]
        reason = "primary" if selected == 0 else "validity"
    records = _records.get()
    if records is not None:
        records.append(dict(candidates=rows, selected=selected, reason=reason))
    if trial is not None:
        from . import challenges

        options = (
            dict(sources=sources, proposals=proposals)
            if isinstance(trial, challenges.Session)
            else {}
        )
        selected = trial.choose(files, diffs, rows, selected, **options)
    return proposals[selected], rows[selected]
