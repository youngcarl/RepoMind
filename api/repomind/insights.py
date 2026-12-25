"""Bounded, tenant-scoped operations metrics from task metadata and event timestamps."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from itertools import groupby
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select

from .diagnostics import _ADVICE
from .provider import MAX_TOKENS_PER_CALL
from .store import Repo, Task, TaskFailure, TaskRetry, Trace
from .timing import distribution, timings

LIMIT = 2000
FAILURE_LIMIT = 12
STATUSES = ("queued", "running", "pending_review", "approved", "rejected", "failed", "cancelled")
STAGES = ("queue", "execution", "model", "verification", "review")
REVIEWED_OR_READY = frozenset({"pending_review", "approved", "rejected"})


def _iso(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now():
    return datetime.now(timezone.utc)


def _query(workspace, repo_id, mode, start, end):
    # LIMIT applies to attempts, not joined events. Avoid two-query inconsistencies
    # under concurrent completion. The extra row detects a truncated sample.
    sample = select(Task.id, Task.repo_id, Task.created_at, Task.status, Task.usage).where(
        Task.workspace == workspace,
        Task.mode == mode,
        Task.created_at >= start,
        Task.created_at < end,
    )
    if repo_id is not None:
        sample = sample.where(Task.repo_id == repo_id)
    recent = sample.order_by(Task.created_at.desc(), Task.id.desc()).limit(LIMIT + 1).subquery()
    row = recent.c
    return (
        select(
            row.id,
            row.repo_id,
            row.created_at,
            row.status,
            row.usage,
            TaskFailure.code,
            TaskRetry.child_id.is_not(None).label("retried"),
            Trace.seq,
            Trace.kind,
            Trace.at,
        )
        .select_from(recent)
        .outerjoin(TaskFailure, TaskFailure.task_id == row.id)
        .outerjoin(TaskRetry, TaskRetry.child_id == row.id)
        .outerjoin(Trace, Trace.task_id == row.id)
        .order_by(row.created_at.desc(), row.id.desc(), Trace.seq)
    )


def _account(aggregate, raw):
    if not isinstance(raw, dict):
        return
    calls = raw.get("calls")
    if type(calls) is not int or not 0 <= calls <= 3:
        return
    aggregate["calls"] += calls
    reported = raw.get("reported_calls")
    # Pre-metering rows lack a denominator: do not silently treat them as free or complete.
    if type(reported) is not int or not 0 < reported <= calls:
        return
    counts = (raw.get("input_tokens"), raw.get("output_tokens"))
    if any(
        type(value) is not int or not 0 <= value <= reported * MAX_TOKENS_PER_CALL
        for value in counts
    ):
        return
    aggregate["reported_calls"] += reported
    aggregate["input_tokens"] += counts[0]
    aggregate["output_tokens"] += counts[1]


def collect(db, principal, *, days, mode, repo_id=None, end=None, details=True):
    if days not in (1, 7, 30) or mode not in ("demo", "remote"):
        raise ValueError("invalid insights filter")
    if repo_id is not None:
        identity = db.scalar(
            select(Repo.id).where(Repo.workspace == principal.workspace, Repo.id == repo_id)
        )
        if identity is None:
            raise HTTPException(404, "记录不存在")
    end = end if end is not None else _now()
    if end.utcoffset() is None:
        raise ValueError("timezone required")
    end = end.astimezone(timezone.utc)
    start = end - timedelta(days=days)
    step = timedelta(hours=1) if days == 1 else timedelta(days=1)
    trend = [
        dict(start=_iso(start + i * step), total=0, failed=0, ready=0)
        for i in range(24 if days == 1 else days)
    ]
    statuses = dict.fromkeys(STATUSES, 0)
    usage = dict(calls=0, reported_calls=0, input_tokens=0, output_tokens=0)
    latency = defaultdict(list)
    codes = Counter()
    failures = []
    truncated = False
    total = retries = repairs = recovered = 0
    statement = _query(principal.workspace, repo_id, mode, _iso(start), _iso(end))
    with db.execute(statement.execution_options(yield_per=512)) as result:
        for _, rows in groupby(result, key=lambda r: r.id):
            if total >= LIMIT:
                truncated = True
                break
            row = next(rows)
            events = [(row.seq, row.kind, row.at)] if row.seq is not None else []
            events.extend((entry.seq, entry.kind, entry.at) for entry in rows)
            total += 1
            retries += int(row.retried)
            statuses[row.status] += 1
            reached = row.status in REVIEWED_OR_READY
            index = (datetime.fromisoformat(row.created_at) - start) // step
            bucket = trend[index]
            bucket["total"] += 1
            bucket["ready"] += int(reached)
            if mode == "remote":
                _account(usage, row.usage)
            if any(kind == "repair" for _, kind, _ in events):
                repairs += 1
                recovered += int(reached)
            if row.status == "failed":
                bucket["failed"] += 1
                code = (
                    row.code
                    if row.code in _ADVICE and not row.code.startswith("cancelled")
                    else "task_failed"
                )
                codes[code] += 1
                if details and len(failures) < FAILURE_LIMIT:
                    failures.append(
                        dict(
                            task_id=row.id,
                            repo_id=row.repo_id,
                            created_at=row.created_at,
                            code=code,
                            title=_ADVICE[code][0],
                        )
                    )
            for stage, samples in timings(events).items():
                latency[stage].extend(samples)
    return dict(
        mode=mode,
        days=days,
        window_start=_iso(start),
        window_end=_iso(end),
        scope="workspace" if repo_id is None else "repository",
        limit=LIMIT,
        truncated=truncated,
        total=total,
        statuses=statuses,
        retries=retries,
        repairs=repairs,
        recovered=recovered,
        usage=usage,
        trend=trend,
        latency={stage: distribution(latency[stage]) for stage in STAGES},
        diagnoses=[
            dict(code=code, title=_ADVICE[code][0], count=count)
            for code, count in sorted(codes.items(), key=lambda p: (-p[1], p[0]))
        ],
        failures=failures,
    )


def build_router(cfg, sessions, principal):
    router = APIRouter(prefix="/api/insights")

    def filters(
        days: Literal["1", "7", "30"] = "7",
        mode: Literal["remote", "demo"] | None = None,
        repo_id: str | None = Query(None, min_length=1, max_length=32),
    ):
        return dict(
            days=int(days), mode=mode or ("demo" if cfg.demo else "remote"), repo_id=repo_id
        )

    @router.get("")
    def dashboard(p=Depends(principal), query=Depends(filters)):
        with sessions() as db:
            return collect(db, p, **query)

    @router.get("/report")
    def report(p=Depends(principal), query=Depends(filters)):
        from .insights_report import render

        with sessions() as db:
            snapshot = collect(db, p, **query, details=False)
        name = f"repomind-insights-{query['mode']}-{query['days']}d.html"
        return Response(
            render(snapshot),
            media_type="text/html",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; sandbox",
            },
        )

    return router
