"""Revision-bound line discussions. Serialize all review decisions on the parent task."""

from __future__ import annotations

from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update

from . import anchors
from .indexer import MAX_PATH
from .snapshots import digest
from .store import Repo, ReviewEvent, Task, Trace, append, uid

MAX_THREADS = 50
MAX_EVENTS = MAX_THREADS * 3
INCONSISTENT = "评审记录与当前补丁不一致，请核对历史记录"
STALE = "讨论或补丁已有更新，请刷新讨论后重试"


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    patch_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=0, le=MAX_EVENTS)


class Comment(Version):
    body: str = Field(min_length=1, max_length=1000)

    @field_validator("body")
    @classmethod
    def validate_body(cls, text):
        if not text.strip() or any(ord(c) < 32 and c not in "\n\r\t" for c in text):
            raise ValueError("请输入非空纯文本")
        return text.strip()


class NewThread(Comment):
    path: str = Field(min_length=1, max_length=MAX_PATH)
    side: Literal["old", "new"]
    line: int = Field(ge=1, le=2_147_483_647)


def lock_pending(db, principal, tid):
    """First SQL statement in every write transaction. SQLite ignores SELECT FOR UPDATE.

    A no-op UPDATE acquires the writer lock on SQLite and a row lock on PostgreSQL.
    A subsequent READ COMMITTED query sees all previously committed discussion events.
    """
    owned = (Task.workspace == principal.workspace, Task.id == tid)
    task = db.scalar(
        update(Task)
        .where(*owned, Task.status == "pending_review")
        .values(seq=Task.seq)
        .returning(Task)
    )
    if task is None:
        if not db.scalar(select(Task.id).where(*owned)):
            raise HTTPException(404, "记录不存在")
        raise HTTPException(409, "当前任务不在待评审状态，请刷新")
    return task


def _lines(task):
    try:
        return anchors.changed_lines(task.diff)
    except ValueError:
        raise HTTPException(409, INCONSISTENT) from None


def _audit(db, task, history):
    # Only compare two separate reads when the parent row is write-locked or
    # terminal. Live GETs must not misclassify a concurrent append as data loss.
    trace = db.execute(
        select(Trace.kind, Trace.at)
        .where(Trace.task_id == task.id, Trace.kind.in_([kind for kind, _ in _TRACE.values()]))
        .order_by(Trace.seq)
        .limit(MAX_EVENTS + 1)
    )
    if list(trace) != [(_TRACE.get(e.action, (None,))[0], e.at) for e in history]:
        raise HTTPException(409, INCONSISTENT)


def snapshot(db, task, *, audit=False):
    if not task.diff:
        raise HTTPException(409, "没有可供讨论的补丁")
    sha = sha256(task.diff.encode()).hexdigest()
    history = db.scalars(
        select(ReviewEvent)
        .where(ReviewEvent.task_id == task.id)
        .order_by(ReviewEvent.revision)
        .limit(MAX_EVENTS + 1)
    ).all()
    if audit:
        _audit(db, task, history)
    lines = _lines(task) if history else set()
    threads = {}
    active = set()
    for n, e in enumerate(history, 1):
        if e.revision != n or e.patch_sha256 != sha or n > MAX_EVENTS:
            raise HTTPException(409, INCONSISTENT)
        if (e.actor == task.requested_by) != (e.action == "reply"):
            raise HTTPException(409, INCONSISTENT)
        thread = threads.get(e.thread_id)
        if e.action == "open":
            anchor = (e.path, e.side, e.line)
            if thread or anchor not in lines or anchor in active or len(threads) >= MAX_THREADS:
                raise HTTPException(409, INCONSISTENT)
            active.add(anchor)
            thread = threads[e.thread_id] = dict(
                id=e.thread_id,
                path=e.path,
                side=e.side,
                line=e.line,
                messages=[],
                resolved_at=None,
                resolved_by=None,
            )
        elif not thread or thread["resolved_at"] is not None:
            raise HTTPException(409, INCONSISTENT)
        elif e.action == "resolve" and len(thread["messages"]) == 2:
            thread.update(resolved_at=e.at, resolved_by=e.actor)
            active.remove((thread["path"], thread["side"], thread["line"]))
            continue
        elif e.action != "reply" or len(thread["messages"]) != 1:
            raise HTTPException(409, INCONSISTENT)
        if not e.body or not e.body.strip():
            raise HTTPException(409, INCONSISTENT)
        thread["messages"].append(
            dict(
                actor=e.actor,
                role="developer" if e.action == "reply" else "reviewer",
                at=e.at,
                body=e.body,
            )
        )
    return dict(patch_sha256=sha, revision=len(history), threads=list(threads.values()))


def approval(db, task, revision, patch_sha256):
    view = snapshot(db, task, audit=True)
    if patch_sha256 is not None and patch_sha256 != view["patch_sha256"]:
        raise HTTPException(409, STALE)
    if any(row["resolved_at"] is None for row in view["threads"]):
        raise HTTPException(409, "仍有未解决的行讨论，作者答复并由评审人解决后方可通过")
    if (0 if revision is None else revision) != view["revision"]:
        raise HTTPException(409, STALE)
    binding = dict(patch_sha256=view["patch_sha256"])
    if view["threads"]:
        binding.update(thread_revision=revision, thread_digest=digest(view))
    return binding


def export_summary(db, task):
    """Never attach private conversation text, authors or thread IDs to a handoff."""
    view = snapshot(db, task, audit=True)
    review = task.review or {}
    if "handoff_version" in review:
        # Missing v2 evidence is corruption, not permission to downgrade to v1.
        base = db.scalar(
            select(Repo.revision).where(Repo.id == task.repo_id, Repo.workspace == task.workspace)
        )
        if (
            type(review["handoff_version"]) is not int
            or review["handoff_version"] != 2
            or not base
            or review.get("base_revision") != base
            or review.get("patch_sha256") != view["patch_sha256"]
            or not review.get("actor")
            or review["actor"] == task.requested_by
        ):
            raise HTTPException(409, INCONSISTENT)
    # Previously approved tasks can predate digest capture. Never synthesize
    # historic evidence; if a digest exists it must match byte-for-byte.
    if review.get("decision") != "approve" or (
        "patch_sha256" in review and review["patch_sha256"] != view["patch_sha256"]
    ):
        raise HTTPException(409, INCONSISTENT)
    if not view["threads"] and not {"thread_revision", "thread_digest"}.intersection(review):
        return None
    if (
        review.get("thread_revision") != view["revision"]
        or review.get("thread_digest") != digest(view)
        or any(t["resolved_at"] is None for t in view["threads"])
    ):
        raise HTTPException(409, INCONSISTENT)
    return dict(
        revision=view["revision"],
        resolved=[{k: t[k] for k in ("path", "side", "line")} for t in view["threads"]],
    )


_TRACE = {
    "open": ("thread_opened", "评审人提出行讨论"),
    "reply": ("thread_replied", "任务发起人已答复"),
    "resolve": ("thread_resolved", "评审人已解决行讨论"),
}


def _write(db, p, tid, data, action, thread_id=None):
    if p.role != ("developer" if action == "reply" else "reviewer"):
        raise HTTPException(403, "当前角色无法执行此操作")
    task = lock_pending(db, p, tid)
    if (task.requested_by == p.actor) != (action == "reply"):
        raise HTTPException(403, "仅任务发起人可答复，发起人不可自行评审")
    view = snapshot(db, task, audit=True)
    if data.revision != view["revision"] or data.patch_sha256 != view["patch_sha256"]:
        raise HTTPException(409, STALE)

    threads = view["threads"]
    fields = {}
    if action == "open":
        if len(threads) >= MAX_THREADS:
            raise HTTPException(409, "此任务已达到 50 条讨论上限")
        anchor = (data.path, data.side, data.line)
        if anchor not in _lines(task):
            raise HTTPException(422, "请选择当前补丁中新增或删除的代码行")
        if any(
            not t["resolved_at"] and (t["path"], t["side"], t["line"]) == anchor for t in threads
        ):
            raise HTTPException(409, "此行已有未解决的讨论")
        fields = dict(path=data.path, side=data.side, line=data.line)
        thread_id = uid()
    else:
        item = next((t for t in threads if t["id"] == thread_id), None)
        if not item:
            raise HTTPException(404, "讨论不存在")
        if item["resolved_at"]:
            raise HTTPException(409, "此讨论已解决")
        if action == "reply" and len(item["messages"]) != 1:
            raise HTTPException(409, "此讨论已答复，请等待评审人确认")
        if action == "resolve" and len(item["messages"]) != 2:
            raise HTTPException(409, "请等待发起人答复后再解决")
        anchor = (item["path"], item["side"], item["line"])
    kind, label = _TRACE[action]
    append(
        db,
        task,
        kind,
        f"{label} · {'旧' if anchor[1] == 'old' else '新'}行 {anchor[2]}",
        [anchor[0]],
    )
    db.add(
        ReviewEvent(
            task_id=tid,
            revision=view["revision"] + 1,
            patch_sha256=view["patch_sha256"],
            thread_id=thread_id,
            action=action,
            actor=p.actor,
            at=task.updated_at,
            body=None if action == "resolve" else data.body,
            **fields,
        )
    )
    db.flush()
    return snapshot(db, task)


def build_router(sessions, principal):
    router = APIRouter(prefix="/api/tasks/{tid}/threads")

    @router.get("")
    def read(tid: str, p=Depends(principal)):
        with sessions() as db:
            task = db.scalar(select(Task).where(Task.workspace == p.workspace, Task.id == tid))
            if task is None:
                raise HTTPException(404, "记录不存在")
            if task.status not in {"pending_review", "approved", "rejected"}:
                raise HTTPException(409, "任务未进入评审阶段")
            return snapshot(db, task)

    @router.post("")
    def create(tid: str, data: NewThread, p=Depends(principal)):
        with sessions.begin() as db:
            return _write(db, p, tid, data, "open")

    @router.post("/{thread_id}/reply")
    def reply(tid: str, thread_id: str, data: Comment, p=Depends(principal)):
        with sessions.begin() as db:
            return _write(db, p, tid, data, "reply", thread_id)

    @router.post("/{thread_id}/resolve")
    def resolve(tid: str, thread_id: str, data: Version, p=Depends(principal)):
        with sessions.begin() as db:
            return _write(db, p, tid, data, "resolve", thread_id)

    return router
