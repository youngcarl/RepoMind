"""Live role-specific work, with a single SQL snapshot for totals and page."""

from __future__ import annotations

import base64
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, func, or_, select, true, tuple_

from .snapshots import digest
from .store import Repo, ReviewEvent, Task, TaskRevision

KINDS = ("review", "resolve", "reply", "revise")


class InboxItem(BaseModel):
    task_id: str
    repo_id: str
    repo_name: str
    requested_by: str
    created_at: str
    updated_at: str
    mode: str
    kind: Literal["review", "resolve", "reply", "revise"]
    thread_id: str | None
    reply_count: int
    resolve_count: int


class InboxCounts(BaseModel):
    review: int
    resolve: int
    reply: int
    revise: int


class InboxPage(BaseModel):
    counts: InboxCounts
    items: list[InboxItem]
    next_cursor: str | None


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["all", "review", "resolve", "reply", "revise"] = "all"
    repo_id: str | None = Field(None, min_length=1, max_length=32, pattern=r"^[^\x00]+$")
    limit: int = Field(10, ge=1, le=50)
    cursor: str | None = Field(None, max_length=512, pattern=r"^[a-zA-Z0-9_-]+$")


def _encode(scope, created_at, task_id):
    # Consistency check, not a capability. No raw identity or credential in URLs.
    key = [created_at, task_id]
    data = json.dumps([*key, digest([scope, key])], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode(scope, token):
    try:
        data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode())
        if isinstance(data, list) and len(data) == 3:
            stamp, tid, _ = data
            if (
                isinstance(stamp, str)
                and 0 < len(stamp) <= 40
                and isinstance(tid, str)
                and 0 < len(tid) <= 32
                and "\0" not in stamp + tid
                and _encode(scope, stamp, tid) == token
            ):
                return stamp, tid
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "分页位置无效或筛选已变化，请从第一页重新查看。")


def _work(p, repo_id, remote):
    reviewer = p.role == "reviewer"
    pending = Task.status == "pending_review"
    allowed = pending
    if not reviewer and remote:
        allowed = or_(
            pending,
            and_(
                Task.status == "rejected",
                Task.mode == "remote",
                ~select(TaskRevision.parent_id).where(TaskRevision.parent_id == Task.id).exists(),
            ),
        )
    candidates = (
        select(
            Task.id.label("task_id"),
            Task.repo_id,
            Repo.name.label("repo_name"),
            Task.requested_by,
            Task.created_at,
            Task.updated_at,
            Task.mode,
            Task.status,
        )
        .join(Repo, Repo.id == Task.repo_id)
        .where(
            Task.workspace == p.workspace,
            Repo.workspace == p.workspace,
            allowed,
            Task.requested_by != p.actor if reviewer else Task.requested_by == p.actor,
        )
    )
    if repo_id is not None:
        candidates = candidates.where(Task.repo_id == repo_id)
    candidate_rows = candidates.cte("candidates")
    tasks = candidate_rows.c

    # Discussion history is append-only. Thread identity (not file/line) is
    # essential because the same anchor can be reopened after a resolution.
    event = ReviewEvent
    threads = (
        select(
            event.task_id,
            func.min(event.revision).label("opened"),
            func.max(case((event.action == "reply", 1), else_=0)).label("answered"),
        )
        .join(candidate_rows, tasks.task_id == event.task_id)
        .where(tasks.status == "pending_review")
        .group_by(event.task_id, event.thread_id)
        .having(func.max(case((event.action == "resolve", 1), else_=0)) == 0)
        .cte("unresolved")
        .c
    )
    summary = (
        select(
            threads.task_id,
            func.count().label("total"),
            func.sum(threads.answered).label("answered"),
            func.min(case((threads.answered == int(reviewer), threads.opened))).label("first"),
        )
        .group_by(threads.task_id)
        .cte("discussion_counts")
    )
    aggregate = summary.c
    resolves = func.coalesce(aggregate.answered, 0)
    replies = func.coalesce(aggregate.total, 0) - resolves
    if reviewer:
        kind = case((resolves > 0, "resolve"), (replies == 0, "review"))
    else:
        kind = case((replies > 0, "reply"), (tasks.status == "rejected", "revise"))
    return (
        select(
            tasks.task_id,
            tasks.repo_id,
            tasks.repo_name,
            tasks.requested_by,
            tasks.created_at,
            tasks.updated_at,
            tasks.mode,
            kind.label("kind"),
            event.thread_id,
            replies.label("reply_count"),
            resolves.label("resolve_count"),
        )
        .select_from(candidate_rows)
        .outerjoin(summary, aggregate.task_id == tasks.task_id)
        .outerjoin(event, and_(event.task_id == tasks.task_id, event.revision == aggregate.first))
        .cte("work")
    )


def collect(db, p, filters, remote):
    scope = ["inbox-1", p.workspace, p.actor, p.role, remote, filters.repo_id, filters.kind]
    key = _decode(scope, filters.cursor) if filters.cursor else None
    if (
        filters.repo_id is not None
        and db.scalar(
            select(Repo.id).where(Repo.workspace == p.workspace, Repo.id == filters.repo_id)
        )
        is None
    ):
        raise HTTPException(404, "记录不存在")
    work = _work(p, filters.repo_id, remote)
    kind = work.c.kind
    # Aggregate before keyset filtering. Preserve counts even when there is no
    # next item (e.g. a teammate closed all remaining reviews between reads).
    totals = select(*(func.count(case((kind == k, 1))).label(k) for k in KINDS)).subquery()
    page = select(work).where(kind.is_not(None) if filters.kind == "all" else kind == filters.kind)
    if key:
        page = page.where(tuple_(work.c.created_at, work.c.task_id) > key)
    page = page.order_by(work.c.created_at, work.c.task_id).limit(filters.limit + 1).subquery()
    statement = (
        select(totals, page)
        .select_from(totals.outerjoin(page, true()))
        .order_by(page.c.created_at, page.c.task_id)
    )
    rows = db.execute(statement).mappings().all()
    counts = {k: rows[0][k] for k in KINDS}
    items = [{k: row[k] for k in page.c.keys()} for row in rows[: filters.limit] if row["task_id"]]
    cursor = None
    if len(rows) > filters.limit:
        cursor = _encode(scope, items[-1]["created_at"], items[-1]["task_id"])
    return dict(items=items, counts=counts, next_cursor=cursor)


def build_router(cfg, sessions, principal):
    router = APIRouter()

    @router.get("/api/inbox", response_model=InboxPage)
    def inbox(request: Request, filters: Annotated[Filters, Query()], p=Depends(principal)):
        if len(request.query_params.multi_items()) != len(request.query_params):
            raise HTTPException(422, "请勿重复指定筛选条件。")
        with sessions() as db:
            return collect(db, p, filters, cfg.remote)

    return router
