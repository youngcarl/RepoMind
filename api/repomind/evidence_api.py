"""Tenant-scoped, read-only evidence. No backfill, provider or execution."""

from __future__ import annotations

from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import defer

from . import context_api, evidence, evidence_map, materialize, references, sandbox
from .flow import FlowError, _context
from .sample import SAMPLE_FILES, SAMPLE_PROMPT
from .snapshots import digest
from .store import EvidenceReceipt, Repo, Trace

CHANGED = "变更依据与原任务、快照或请求记录不一致，请核对记录。"


def _require(condition):
    if not condition:
        raise ValueError(CHANGED)


def _rebuild(db, task, repo):
    traces = db.scalars(
        select(Trace)
        .where(Trace.task_id == task.id, Trace.kind.in_(("model", "plan")))
        .order_by(Trace.seq)
    ).all()
    calls = [t.seq for t in traces if t.kind == "model"]
    plans = [t for t in traces if t.kind == "plan"]
    _require(plans and type(task.usage["calls"]) is int and task.usage["calls"] == len(calls))
    plan = plans[-1]
    paths = plan.paths
    _require(isinstance(paths, list) and paths and len(paths) == len(set(paths)))
    _require(set(sandbox.changed_paths(task.diff)).issubset(paths))
    if task.mode == "demo":
        _require(
            not calls
            and repo.sample
            and repo.files == SAMPLE_FILES
            and task.prompt == SAMPLE_PROMPT
        )
        sources = _context(repo.files, paths, task.refs)
        return [{**evidence.replay(repo.files, task.refs, sources), "seq": plan.seq}], None

    _require(
        task.mode == "remote"
        and len(plans) == 1
        and len(calls) in (2, 3)
        and calls[0] < plan.seq < calls[1]
    )
    return remote_frames(db, task, repo, calls, paths)


def remote_frames(db, task, repo, calls, paths):
    """Reproject the original windows, including tasks stopped before planning completed."""
    prepared = context_api.historical_prepared(db, task, repo)
    receipt = prepared.preview
    _require(digest(task.refs) == digest(prepared.refs))
    sources = {}
    if paths is not None:
        _require(set(paths).issubset(receipt["inventory"]))
        sources = _context(
            prepared.files,
            paths,
            prepared.refs,
            (*receipt.get("pinned_windows", ()), *receipt.get("bridge_windows", ())),
        )
        _require(list(sources) == paths)
    frames = []
    for seq, stage in zip(calls, evidence.STAGES):
        payload = {"evidence": receipt["evidence"]} if stage == "planning" else {"sources": sources}
        frames.append({**evidence.capture(prepared, payload, stage), "seq": seq})
    return frames, prepared


def report(db, task, *, with_references=False):
    if not task.diff:
        raise HTTPException(409, "任务尚无可核对的代码差异。")
    repo = db.scalar(
        select(Repo)
        .where(Repo.id == task.repo_id, Repo.workspace == task.workspace)
        .options(defer(Repo.graph))
    )
    if repo is None:
        raise HTTPException(404, "记录不存在")
    try:
        patch = sha256(task.diff.encode()).hexdigest()
        _require(digest(repo.files) == repo.revision)
        common = dict(task_id=task.id, mode=task.mode, revision=repo.revision, patch_sha256=patch)
        row = db.get(EvidenceReceipt, task.id)
        if task.mode == "external":
            from . import intake

            intake.inspect(db, task, repo)
            _require(row is None)
        if row is None:
            if with_references:
                return references.TaskReferences(
                    **common,
                    status="unavailable",
                    reason="该任务没有留存变更依据，无法核对需求引用。",
                    stages=[],
                    items=[],
                    omitted=0,
                )
            return dict(
                **common,
                status="unavailable",
                reason="该任务没有留存变更依据，不从差异反推当时的上下文。",
                attempts=0,
                windows=[],
                retrieval=[],
                hunks=[],
            )
        _require(row.patch_sha256 == patch and row.seal == evidence.checksum(task, row))
        frames, prepared = _rebuild(db, task, repo)
        # Compare canonical digests rather than Python equality (1 == True).
        _require(digest(frames) == digest(row.frames))
        materialize.apply_patch(repo.files, task.diff)
        windows = frames[-1]["windows"]
        retrieval = frames[0]["retrieval"]
        if with_references:
            touches = evidence_map.TouchIndex()
            evidence_map.hunks(repo.files, task.diff, windows, retrieval, touches=touches)
            return references.project(common, task.prompt, prepared, frames, touches)
        return dict(
            **common,
            status="recorded" if task.mode == "remote" else "replay",
            attempts=len(frames) - 1 if task.mode == "remote" else 1,
            windows=windows,
            retrieval=retrieval,
            hunks=evidence_map.hunks(repo.files, task.diff, windows, retrieval),
            reason=None,
        )
    except (
        KeyError,
        AttributeError,
        IndexError,
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
        FlowError,
    ):
        raise HTTPException(409, CHANGED) from None
