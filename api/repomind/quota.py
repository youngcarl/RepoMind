"""Workspace request budget: matched UTC event and charge, committed before transport."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .store import DailyCalls, Task, TaskCallLimit, Trace


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _period(instant):
    tomorrow = instant.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return instant.date().isoformat(), tomorrow


def _prior(db, workspace, day, reset):
    """For upgrade-day and missing rows only. Task creation dates are not call dates."""
    return db.scalar(
        select(func.count())
        .select_from(Trace)
        .join(Task, Task.id == Trace.task_id)
        .where(
            Task.workspace == workspace,
            Task.mode == "remote",
            Trace.kind == "model",
            Trace.at >= day + "T",
            Trace.at < reset.date().isoformat() + "T",
        )
    )


def _key(workspace, day):
    return (DailyCalls.workspace == workspace, DailyCalls.day == day)


def snapshot(db, workspace: str, limit: int | None, instant=None) -> dict:
    """Read only, no reservation. A later worker always rechecks at the request boundary."""
    day, reset = _period(instant or now_utc())
    used = db.scalar(select(DailyCalls.used).where(*_key(workspace, day)))
    if used is None:
        used = _prior(db, workspace, day, reset)
    remaining = None if limit is None else max(0, limit - used)
    return dict(
        day=day,
        reset_at=reset.isoformat(),
        limit=limit,
        used=used,
        remaining=remaining,
        exhausted=remaining == 0,
    )


def admit(db, task: Task, limit: int | None):
    """Called after the idempotency constraint: a successful replay costs no extra slot."""
    if limit is None:
        return
    instant = now_utc()
    if snapshot(db, task.workspace, limit, instant)["exhausted"]:
        _, reset = _period(instant)
        seconds = max(1, math.ceil((reset - instant).total_seconds()))
        raise HTTPException(
            429,
            "工作区今日远程请求额度已用尽，任务未入队。请在 UTC 零点后核对额度。",
            headers={"Retry-After": str(seconds)},
        )
    db.add(TaskCallLimit(task_id=task.id, ceiling=limit))


def register(db, task: Task, worker_limit: int | None) -> tuple[str, bool]:
    """Inside store.record's fenced transaction, never outside it or around HTTP I/O."""
    if task.mode != "remote":
        raise ValueError("Only remote tasks can register model requests")
    ceiling = db.scalar(select(TaskCallLimit.ceiling).where(TaskCallLimit.task_id == task.id))
    limit = min((n for n in (worker_limit, ceiling) if n is not None), default=None)
    instant = now_utc()
    day, reset = _period(instant)
    key = _key(task.workspace, day)
    if db.scalar(select(DailyCalls.used).where(*key)) is None:
        # Concurrent first writers can both compute a seed. The losing insert must
        # never overwrite the winner's charges; UPDATE evaluates the live counter.
        insert = {"sqlite": sqlite_insert, "postgresql": pg_insert}[db.get_bind().dialect.name]
        db.execute(
            insert(DailyCalls)
            .values(workspace=task.workspace, day=day, used=_prior(db, task.workspace, day, reset))
            .on_conflict_do_nothing(index_elements=[DailyCalls.workspace, DailyCalls.day])
        )
    statement = update(DailyCalls).where(*key)
    if limit is not None:
        statement = statement.where(DailyCalls.used < limit)
    updated = db.scalar(statement.values(used=DailyCalls.used + 1).returning(DailyCalls.used))
    return instant.isoformat(timespec="microseconds"), updated is not None
