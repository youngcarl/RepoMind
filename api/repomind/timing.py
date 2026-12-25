"""Derive observed wall-clock intervals, never estimates, from a single task trace."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta

_STAGES = ("queue", "execution", "model", "verification", "review")
_MILLISECOND = timedelta(milliseconds=1)
_UTC_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|\+00:?00)"
)


def _utc(value: str) -> datetime | None:
    if not isinstance(value, str) or not _UTC_TIME.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _empty() -> dict[str, list[int]]:
    return {stage: [] for stage in _STAGES}


def _observe(samples: list[int], start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and end >= start:
        samples.append((end - start) // _MILLISECOND)


def timings(events: list[tuple[int, str, str]]) -> dict[str, list[int]]:
    """Extract completed spans in trace order. Do not add overlapping durations.

    Sequence gaps are allowed (a projected query may omit unrelated events).
    Duplicate or regressing sequence numbers make the entire order ambiguous.
    A bad timestamp or backwards clock drops open spans, not prior observations.
    Reclaims preserve the first queue interval, but not a single-worker execution
    duration. Seed traces lack a worker claim, so neither duration is inferred.
    """
    samples = _empty()
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        return samples
    previous_seq = -1
    previous_time = None
    queued = execution = model = proposal = ready = None
    saw_queue = saw_start = False
    state = "work"

    for event in events:
        if not isinstance(event, Sequence) or isinstance(event, (str, bytes)) or len(event) != 3:
            return _empty()
        seq, kind, raw_time = event
        if type(seq) is not int or seq <= previous_seq or not isinstance(kind, str) or not kind:
            return _empty()
        previous_seq = seq
        if state == "done":
            continue
        at = _utc(raw_time)
        if at is None or (previous_time is not None and at < previous_time):
            queued = execution = model = proposal = ready = None
        previous_time = at

        if state == "review":
            if kind in {"approved", "rejected"}:
                _observe(samples["review"], ready, at)
                state = "done"
            elif kind in {"started", "ready", "failed", "cancelled"}:
                state = "done"
            continue

        # Flow emits usage on response, even when token counters are absent.
        # A later request never supplies the end of an abandoned request.
        if kind == "usage":
            _observe(samples["model"], model, at)
        model = at if kind == "model" else None

        # Successful patch parsing may emit impact before verification; a failed
        # parse goes straight to verification. Repairs start a new proposal.
        if kind == "verification":
            _observe(samples["verification"], proposal, at)
        if kind != "impact":
            proposal = at if kind == "proposal" else None

        if kind == "queued":
            if saw_start:
                execution = None
            queued = None if saw_queue else at
            saw_queue = True
        elif kind == "started":
            if not saw_start:
                _observe(samples["queue"], queued, at)
                execution = at
                saw_start = True
            else:
                execution = None
        elif kind in {"ready", "failed"}:
            _observe(samples["execution"], execution, at)
            if kind == "ready":
                ready = at
                state = "review"
            else:
                state = "done"
        elif kind in {"cancelled", "approved", "rejected"}:
            state = "done"
    return samples


def distribution(samples: list[int]) -> dict[str, int | None]:
    """Nearest rank (one-based ceil(n * p)), with no interpolation or zero imputation."""
    if not isinstance(samples, Sequence) or isinstance(samples, (str, bytes, bytearray)):
        samples = []
    values = sorted(v for v in samples if type(v) is int and v >= 0)
    n = len(values)
    return {
        "count": n,
        "p50_ms": values[(50 * n - 1) // 100] if n else None,
        "p95_ms": values[(95 * n - 1) // 100] if n else None,
    }
