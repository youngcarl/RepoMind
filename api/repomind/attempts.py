"""Read only the source ranges registered before remote requests, even without a diff."""

from hashlib import sha256
from re import fullmatch
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import evidence, evidence_api, materialize, revisions, sandbox
from .flow import FlowError
from .snapshots import digest
from .store import EvidenceReceipt, TaskScope, Trace


class AttemptSpan(BaseModel):
    path: str
    start: int
    end: int
    start_column: int
    end_column: int
    characters: int
    sha256: str
    pinned: bool


class Attempt(BaseModel):
    seq: int
    stage: Literal["planning", "edit", "repair"]
    spans: list[AttemptSpan]


class AttemptReport(BaseModel):
    task_id: str
    repo_id: str
    revision: str
    context_digest: str | None
    status: Literal["recorded", "none", "unavailable"]
    attempts: list[Attempt]


def _require(ok):
    if not ok:
        raise ValueError("inconsistent request history")


def report(db, task):
    if task.mode != "remote" or task.status not in (
        "failed",
        "cancelled",
        "pending_review",
        "approved",
        "rejected",
    ):
        raise HTTPException(409, "仅在远程任务停止执行后可核对请求范围。")
    repo = revisions.original(db, task)
    try:
        return _report(db, task, repo)
    except (
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ValueError,
        RecursionError,
        OverflowError,
        FlowError,
    ):
        raise HTTPException(409, "请求范围与原任务、快照或请求记录不一致。") from None


def _report(db, task, repo):
    _require(digest(repo.files) == repo.revision and isinstance(task.diff, str))
    scope = db.get(TaskScope, task.id)
    if scope:
        _require(fullmatch("[a-f0-9]{64}", scope.digest))
    common = dict(
        task_id=task.id,
        repo_id=repo.id,
        revision=repo.revision,
        context_digest=scope.digest if scope else None,
    )
    traces = db.execute(
        select(Trace.kind, Trace.seq, Trace.paths)
        .where(Trace.task_id == task.id, Trace.kind.in_(("model", "plan", "repair")))
        .order_by(Trace.seq)
    ).all()
    calls = [t.seq for t in traces if t.kind == "model"]
    plans = [t for t in traces if t.kind == "plan"]
    repairs = [t.seq for t in traces if t.kind == "repair"]
    n = task.usage["calls"]
    _require(
        type(n) is int
        and 0 <= n <= 3
        and n == len(calls)
        and all(0 < t.seq <= task.seq for t in traces)
    )
    row = db.get(EvidenceReceipt, task.id)
    if row is None:
        _require(n or not task.diff)
        return AttemptReport(**common, status="unavailable" if n else "none", attempts=[])
    _require(n and scope and row.seal == evidence.checksum(task, row))
    _require(row.patch_sha256 == (sha256(task.diff.encode()).hexdigest() if task.diff else None))
    # A plan or repair decision can precede cancellation or a quota denial.
    # Only model events are registrations.
    _require(len(plans) <= 1 and len(repairs) <= 1)
    _require(n < 2 or (plans and plans[0].seq < calls[1]))
    _require(n < 3 or (repairs and repairs[0] < calls[2]))
    _require(not plans or calls[0] < plans[0].seq)
    _require(not repairs or (n >= 2 and calls[1] < repairs[0]))
    paths = plans[0].paths if plans else None
    if plans:
        _require(isinstance(paths, list) and paths and len(paths) == len(set(paths)))
    if task.diff:
        _require(n >= 2 and set(sandbox.changed_paths(task.diff)).issubset(paths))
        materialize.apply_patch(repo.files, task.diff)
    frames, _ = evidence_api.remote_frames(db, task, repo, calls, paths)
    _require(digest(frames) == digest(row.frames))
    return AttemptReport(
        **common,
        status="recorded",
        attempts=[
            Attempt(
                seq=f["seq"],
                stage=f["stage"],
                spans=f["retrieval"] if f["stage"] == "planning" else f["windows"],
            )
            for f in frames
        ],
    )
