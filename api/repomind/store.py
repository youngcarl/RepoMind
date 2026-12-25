"""Database queue. A lease token fences stale workers and the task row sequences its events."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, defer, mapped_column, sessionmaker

from .diagnostics import QUOTA_ERROR, diagnosis


def uid():
    return uuid.uuid4().hex


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Base(DeclarativeBase):
    pass


class Repo(Base):
    __tablename__ = "repositories"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    workspace: Mapped[str] = mapped_column(String(100), index=True)
    name: Mapped[str] = mapped_column(String(100))
    revision: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(40), default=utc)
    sample: Mapped[bool] = mapped_column(default=False)
    files: Mapped[dict] = mapped_column(JSON)
    graph: Mapped[dict] = mapped_column(JSON)

    def public(self):
        return {
            **{k: getattr(self, k) for k in ("id", "name", "revision", "created_at", "sample")},
            **{k: self.graph[k] for k in ("files", "symbols", "edges")},
        }


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("workspace", "requested_by", "idem"),
        Index("ix_tasks_claim", "status", "lease_until", "created_at"),
        Index("ix_tasks_recent", "workspace", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    workspace: Mapped[str] = mapped_column(String(100))
    repo_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"))
    requested_by: Mapped[str] = mapped_column(String(100))
    prompt: Mapped[str] = mapped_column(Text)
    idem: Mapped[str] = mapped_column(String(96))
    mode: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(24), default="queued")
    model: Mapped[str | None] = mapped_column(String(150))
    created_at: Mapped[str] = mapped_column(String(40), default=utc)
    updated_at: Mapped[str] = mapped_column(String(40), default=utc)
    lease: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[float] = mapped_column(Float, default=0.0)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")
    plan: Mapped[list] = mapped_column(JSON, default=list)
    refs: Mapped[list] = mapped_column(JSON, default=list)
    diff: Mapped[str] = mapped_column(Text, default="")
    checks: Mapped[list] = mapped_column(JSON, default=list)
    review: Mapped[dict | None] = mapped_column(JSON)
    usage: Mapped[dict] = mapped_column(
        JSON, default=lambda: dict(input_tokens=0, output_tokens=0, calls=0, reported_calls=0)
    )
    error: Mapped[str | None] = mapped_column(Text)

    def public(self):
        return {
            k: getattr(self, k)
            for k in (
                "id",
                "repo_id",
                "prompt",
                "mode",
                "status",
                "model",
                "created_at",
                "updated_at",
                "requested_by",
                "summary",
                "plan",
                "refs",
                "diff",
                "checks",
                "review",
                "usage",
                "error",
            )
        }


class ImportRecord(Base):
    """Bound to a single task. Never store the incoming patch envelope."""

    __tablename__ = "import_records"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    declaration: Mapped[dict] = mapped_column(JSON)
    gate: Mapped[dict] = mapped_column(JSON)
    ticket: Mapped[str] = mapped_column(String(64))
    seal: Mapped[str] = mapped_column(String(64))


class Derivation(Base):
    """One immutable repository per approved task, and at most one parent per child."""

    __tablename__ = "snapshot_derivations"
    __table_args__ = (
        CheckConstraint("base_id <> head_id"),
        Index("ix_derivation_children", "base_id", "created_at", "task_id"),
    )
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    base_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"))
    head_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), unique=True)
    base_revision: Mapped[str] = mapped_column(String(64))
    head_revision: Mapped[str] = mapped_column(String(64))
    patch_sha256: Mapped[str] = mapped_column(String(64))
    changed_paths: Mapped[list] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[str] = mapped_column(String(40), default=utc)


class ReviewEvent(Base):
    """Ordered, append-only review history. Revision is scoped to one task."""

    __tablename__ = "task_review_events"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    patch_sha256: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(12))
    actor: Mapped[str] = mapped_column(String(100))
    at: Mapped[str] = mapped_column(String(40))
    path: Mapped[str | None] = mapped_column(Text)
    side: Mapped[str | None] = mapped_column(String(3))
    line: Mapped[int | None] = mapped_column(Integer)
    body: Mapped[str | None] = mapped_column(Text)


class EvidenceReceipt(Base):
    """Bound source digests and coordinates, indexed by the immutable attempt ID."""

    __tablename__ = "task_evidence_receipts"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    frames: Mapped[list] = mapped_column(JSON)
    seal: Mapped[str] = mapped_column(String(64))
    patch_sha256: Mapped[str | None] = mapped_column(String(64))


class DailyCalls(Base):
    """UTC counters. A single row update serializes concurrent workers in each tenant."""

    __tablename__ = "workspace_daily_calls"
    __table_args__ = (CheckConstraint("used >= 0"),)
    workspace: Mapped[str] = mapped_column(String(100), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    used: Mapped[int] = mapped_column(BigInteger)


class TaskCallLimit(Base):
    """Keep an API-side cap as a ceiling even for a more permissive worker."""

    __tablename__ = "task_call_limits"
    __table_args__ = (CheckConstraint("ceiling >= 0"),)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    ceiling: Mapped[int] = mapped_column(Integer)


class BudgetStop(Base):
    """Optional companion row. Never persist a candidate request or a fictitious call."""

    __tablename__ = "task_budget_stops"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    stage: Mapped[str] = mapped_column(String(10))
    characters: Mapped[int] = mapped_column(Integer)
    limit: Mapped[int] = mapped_column(Integer)
    source_json: Mapped[int] = mapped_column(Integer)
    repair_extra: Mapped[int] = mapped_column(Integer)
    seal: Mapped[str] = mapped_column(String(64))


class TaskFailure(Base):
    """Only persist the fixed classification, never duplicate a diagnostic trace or logs."""

    __tablename__ = "task_failure_codes"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    code: Mapped[str] = mapped_column(String(40))


class TaskScope(Base):
    """Consent receipt. No source text, raw endpoint, prompt or secret is duplicated here."""

    __tablename__ = "task_contexts"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    excluded_paths: Mapped[list] = mapped_column(JSON)
    provider: Mapped[str] = mapped_column(String(24))


class TaskPins(Base):
    """Only non-empty author selections. No ALTER or backfill of historical receipts."""

    __tablename__ = "task_pins"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    pinned_paths: Mapped[list] = mapped_column(JSON)


def load_scope(db, task_id):
    """Read both immutable parts before detaching the receipt for a worker."""
    receipt = db.get(TaskScope, task_id)
    if receipt is not None:
        selection = db.get(TaskPins, task_id)
        # An absent row is a legacy/default selection. An invalid row must fail closed.
        receipt.pinned_paths = (selection.pinned_paths or None) if selection else []
    return receipt


class TaskRetry(Base):
    """Append-only attempts: at most one successor, and a single source for each retry."""

    __tablename__ = "task_retries"
    parent_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    child_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), unique=True)


class TaskRevision(Base):
    """A rejected proposal may have one independently consented successor."""

    __tablename__ = "task_revisions"
    __table_args__ = (CheckConstraint("parent_id <> child_id"),)
    parent_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    child_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), unique=True)
    rejection_digest: Mapped[str] = mapped_column(String(64))
    base_revision: Mapped[str] = mapped_column(String(64))
    child_scope: Mapped[str] = mapped_column(String(64))


class RouteBinding(Base):
    __tablename__ = "task_routes"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    route_id: Mapped[str] = mapped_column(String(64))


class Trace(Base):
    __tablename__ = "task_events"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[str] = mapped_column(String(40), default=utc)
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    paths: Mapped[list] = mapped_column(JSON)

    def public(self):
        return {k: getattr(self, k) for k in ("seq", "kind", "message", "at", "paths")}


class LeaseLost(Exception):
    pass


class QuotaBlocked(Exception):
    """The terminal event has already committed. No transport or second failure."""


def append(db, task, kind, message, paths=(), *, at=None, evidence=None):
    if kind == "failed" and task.status == "failed":
        # Commit together with the terminal event, subject to the same lease fence.
        db.add(TaskFailure(task_id=task.id, code=diagnosis(task)["code"]))
    task.seq += 1
    task.updated_at = at or utc()
    if evidence is not None or (kind in ("ready", "failed") and task.diff):
        from .evidence import register

        register(db, task, kind, evidence)
    db.add(
        Trace(
            task_id=task.id,
            seq=task.seq,
            kind=kind,
            message=message,
            at=task.updated_at,
            paths=list(dict.fromkeys(paths)),
        )
    )


def open_store(url):
    sqlite = url.startswith("sqlite")
    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False, "timeout": 15} if sqlite else {},
    )
    if sqlite:

        @event.listens_for(engine, "connect")
        def _sqlite(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

    return engine, sessionmaker(engine, expire_on_commit=False)


def take_job(sessions, *, ttl=240):
    """Atomically acquire queued work. Never silently repeat a potentially billed API call."""
    now = time.time()
    with sessions.begin() as db:
        candidate = db.scalar(
            select(Task.id)
            .where(
                (Task.status == "queued") | ((Task.status == "running") & (Task.lease_until < now))
            )
            .order_by(Task.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not candidate:
            return None
        token = uid()
        task = db.scalar(
            update(Task)
            .where(
                Task.id == candidate,
                (Task.status == "queued") | ((Task.status == "running") & (Task.lease_until < now)),
            )
            .values(lease=token, lease_until=now + ttl)
            .returning(Task)
        )
        if task is None:
            return None
        if task.status == "running" and task.mode == "remote":
            task.status = "failed"
            task.lease = None
            task.error = "执行租约已过期，为避免重复计费，远程任务已停止。请核对后手动重试。"
            append(db, task, "failed", task.error)
            return None
        task.status = "running"
        append(db, task, "started", "锁定仓库快照，开始分析需求")
        if task.mode == "remote":
            binding = db.get(RouteBinding, task.id)
            task.route_id = binding.route_id if binding else None
            task.scope = load_scope(db, task.id)
            # Rebuild from the allowed source subset. A cached full index is neither
            # necessary nor a permitted fallback, even if retrieval yields no hits.
            repo = db.get(Repo, task.repo_id, options=[defer(Repo.graph, raiseload=True)])
        else:
            repo = db.get(Repo, task.repo_id)
        return task, repo, token


def record(
    sessions,
    task_id,
    token,
    kind,
    message,
    paths=(),
    *,
    call_limit=None,
    evidence=None,
    budget_stop=None,
    **fields,
):
    blocked = False
    with sessions.begin() as db:
        task = db.scalar(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "running",
                Task.lease == token,
                Task.lease_until >= time.time(),
            )
            .values(lease_until=time.time() + 240)
            .returning(Task)
        )
        if not task:
            raise LeaseLost
        at = None
        if kind == "model":
            from .quota import register

            at, accepted = register(db, task, call_limit)
            blocked = not accepted
        if blocked:
            task.status = "failed"
            task.lease = None
            task.error = QUOTA_ERROR
            # Discard the client's tentative usage increment; the request never started.
            append(db, task, "failed", QUOTA_ERROR, at=at)
        else:
            for key, value in fields.items():
                setattr(task, key, value)
            if task.status != "running":
                task.lease = None
            if budget_stop is not None:
                if kind != "failed" or not budget_stop.matches(task):
                    raise ValueError("Inconsistent pre-send budget metadata")
                db.add(
                    BudgetStop(
                        task_id=task.id,
                        stage=budget_stop.stage,
                        characters=budget_stop.characters,
                        limit=budget_stop.limit,
                        source_json=budget_stop.source_json,
                        repair_extra=budget_stop.repair_extra,
                        seal=budget_stop.checksum(task.id),
                    )
                )
            append(db, task, kind, message, paths, at=at, evidence=evidence)
    if blocked:
        raise QuotaBlocked
