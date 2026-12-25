"""Materialize a reviewed change into a separate, non-executable snapshot."""

from __future__ import annotations

from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, defer

from . import context_api, discussions, indexer, materialize, sandbox, transplant
from .sample import SAMPLE_FILES
from .snapshots import digest
from .store import Derivation, Repo, Task, utc

MAX_LINKS = 20
CHANGED = "评审、补丁或快照不一致，请刷新后核对"
NOT_FOUND = "记录不存在"


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    base_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    patch_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class TransplantRequest(Confirm):
    target_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    target_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


def catalog(workspace):
    """Public snapshot metadata; no source blobs or term dictionaries in list queries."""
    return select(
        Repo.id,
        Repo.name,
        Repo.created_at,
        Repo.revision,
        Repo.sample,
        Repo.graph["files"].label("files"),
        Repo.graph["symbols"].label("symbols"),
        Repo.graph["edges"].label("edges"),
    ).where(Repo.workspace == workspace)


def _metadata(db, workspace, rid):
    row = db.execute(catalog(workspace).where(Repo.id == rid)).mappings().one_or_none()
    if not row:
        raise HTTPException(404, NOT_FOUND)
    return dict(row)


def _links(workspace):
    """Project tenant-checked edges. No patch, conversation, source, graph or prompt."""
    base, head = aliased(Repo), aliased(Repo)
    d = Derivation
    return (
        select(
            d.task_id,
            d.base_id,
            d.head_id,
            base.name.label("base_name"),
            head.name.label("head_name"),
            d.base_revision,
            d.head_revision,
            d.patch_sha256,
            d.created_by,
            d.created_at,
            d.changed_paths,
        )
        .select_from(d)
        .join(Task, Task.id == d.task_id)
        .join(base, base.id == d.base_id)
        .join(head, head.id == d.head_id)
        .where(
            Task.workspace == workspace,
            base.workspace == workspace,
            head.workspace == workspace,
            Task.repo_id == d.base_id,
            Task.status == "approved",
            base.revision == d.base_revision,
            head.revision == d.head_revision,
        )
    )


def lineage(db, workspace, rid):
    if not db.scalar(select(Repo.id).where(Repo.id == rid, Repo.workspace == workspace)):
        raise HTTPException(404, NOT_FOUND)
    # One incoming edge per snapshot. Stop after one sentinel instead of following an
    # unbounded chain. Apply workspace filters in both the anchor and recursive step.
    d = Derivation
    root = _links(workspace).where(d.head_id == rid).add_columns(literal(1).label("depth"))
    chain = root.cte("parents", recursive=True)
    step = (
        _links(workspace)
        .join(chain, d.head_id == chain.c.base_id)
        .where(chain.c.depth <= MAX_LINKS)
        .add_columns((chain.c.depth + 1).label("depth"))
    )
    chain = chain.union_all(step)
    parents = [dict(row) for row in db.execute(select(chain).order_by(chain.c.depth)).mappings()]
    seen = {rid}
    for row in parents:
        row.pop("depth")
        if row["base_id"] in seen:
            raise HTTPException(409, CHANGED)
        seen.add(row["base_id"])
    children = [
        dict(row)
        for row in db.execute(
            _links(workspace)
            .where(d.base_id == rid)
            .order_by(d.created_at.desc(), d.task_id.desc())
            .limit(MAX_LINKS + 1)
        ).mappings()
    ]
    return dict(
        ancestors=parents[:MAX_LINKS],
        children=children[:MAX_LINKS],
        ancestors_truncated=len(parents) > MAX_LINKS,
        children_truncated=len(children) > MAX_LINKS,
    )


def _result(db, workspace, tid):
    # Check existence first. A GET racing the first commit may observe the old
    # empty state, but must never interpret the newly committed row as damage.
    if db.get(Derivation, tid) is None:
        return {"derivation": None, "repo": None}
    link = db.execute(_links(workspace).where(Derivation.task_id == tid)).mappings().one_or_none()
    if link is None:
        raise HTTPException(409, CHANGED)
    repo = _metadata(db, workspace, link["head_id"])
    return {"derivation": dict(link), "repo": repo}


def _validate(db, task, repo, data):
    review = task.review or {}
    if not isinstance(review, dict) or (
        review.get("decision") != "approve"
        or not review.get("actor")
        or review.get("actor") == task.requested_by
        or not task.diff
        or not task.checks
        or any(
            not isinstance(c, dict) or c.get("status") not in ("passed", "skipped")
            for c in task.checks
        )
        or not review.get("patch_sha256")
        or task.mode not in ("remote", "demo", "external")
        or (task.mode == "demo" and (not repo.sample or repo.files != SAMPLE_FILES))
        or review.get("patch_sha256") != data.patch_sha256
        or sha256(task.diff.encode()).hexdigest() != data.patch_sha256
        or repo.revision != data.base_revision
        or digest(repo.files) != data.base_revision
        or review.get("base_revision", repo.revision) != repo.revision
    ):
        raise HTTPException(409, CHANGED)
    discussions.export_summary(db, task)
    context_api.patch_receipt(db, task, repo)


def _preview_inputs(db, workspace, tid, data):
    # Resolve both sides inside the same tenant before inspecting any content.
    task = db.scalar(select(Task).where(Task.id == tid, Task.workspace == workspace))
    if not task:
        raise HTTPException(404, NOT_FOUND)
    query = select(Repo).where(Repo.workspace == workspace).options(defer(Repo.graph))
    target = db.scalar(query.where(Repo.id == data.target_id))
    base = db.scalar(query.where(Repo.id == task.repo_id))
    if not base or not target:
        raise HTTPException(404, NOT_FOUND)
    if base.id == target.id:
        raise HTTPException(422, "请选择另一份目标快照")
    if task.status != "approved":
        raise HTTPException(409, "请先通过独立评审")
    if (
        not isinstance(task.review, dict)
        or task.review.get("base_revision") != data.base_revision
        or not isinstance(task.diff, str)
        or not isinstance(task.checks, list)
        or target.revision != data.target_revision
        or digest(target.files) != data.target_revision
    ):
        raise HTTPException(409, CHANGED)
    _validate(db, task, base, data)
    return base.files, task.diff, target.files


def _create(db, p, tid, data):
    # The task is the idempotency boundary. PostgreSQL locks only this task.
    # SQLite ignores FOR UPDATE, so take its writer reservation before the first read.
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    task = db.scalar(
        select(Task).where(Task.id == tid, Task.workspace == p.workspace).with_for_update()
    )
    if not task:
        raise HTTPException(404, NOT_FOUND)
    if task.requested_by != p.actor:
        raise HTTPException(403, "仅任务发起人可生成快照")
    if task.status != "approved":
        raise HTTPException(409, "请先通过独立评审")
    repo = db.scalar(
        select(Repo)
        .where(Repo.id == task.repo_id, Repo.workspace == p.workspace)
        .options(defer(Repo.graph))
        .with_for_update(read=True)
    )
    if not repo:
        raise HTTPException(404, NOT_FOUND)
    _validate(db, task, repo, data)

    prior = db.get(Derivation, tid)
    if prior:
        # Reject stale confirmations even on retries. Never silently re-create a damaged row.
        child = db.scalar(
            select(Repo)
            .where(Repo.id == prior.head_id, Repo.workspace == p.workspace)
            .options(defer(Repo.graph))
        )
        if (
            prior.base_id != task.repo_id
            or prior.patch_sha256 != data.patch_sha256
            or prior.created_by != p.actor
            or not child
            or child.sample
            or digest(child.files) != prior.head_revision
        ):
            raise HTTPException(409, CHANGED)
        return _result(db, p.workspace, tid), 200

    try:
        files = materialize.apply_patch(repo.files, task.diff)
        # Never launch user code, a container or a provider inside this transaction.
        checks = sandbox.verify(repo.files, files, run_tests=False)
        if any(c["status"] == "failed" for c in checks):
            raise HTTPException(409, "派生快照未通过静态复核")
        graph = indexer.build_index(files)
    except (ValueError, RecursionError, OverflowError):
        raise HTTPException(409, "无法从原快照准确重建补丁，请重新核对变更") from None
    now = utc()
    child = Repo(
        workspace=p.workspace,
        name=f"{repo.name[:76]} · {tid[:8]}",
        revision=digest(files),
        created_at=now,
        sample=False,
        files=files,
        graph=graph,
    )
    db.add(child)
    db.flush()
    db.add(
        Derivation(
            task_id=tid,
            base_id=repo.id,
            head_id=child.id,
            base_revision=repo.revision,
            head_revision=child.revision,
            patch_sha256=data.patch_sha256,
            created_by=p.actor,
            created_at=now,
            changed_paths=sorted(k for k, v in files.items() if repo.files[k] != v),
        )
    )
    db.flush()
    return _result(db, p.workspace, tid), 201


def build_router(sessions, principal):
    router = APIRouter(prefix="/api")

    @router.get("/repos/{rid}")
    def metadata(rid: str, p=Depends(principal)):
        with sessions() as db:
            return _metadata(db, p.workspace, rid)

    @router.get("/repos/{rid}/lineage")
    def history(rid: str, p=Depends(principal)):
        with sessions() as db:
            return lineage(db, p.workspace, rid)

    @router.get("/tasks/{tid}/snapshot")
    def current(tid: str, p=Depends(principal)):
        with sessions() as db:
            if not db.scalar(select(Task.id).where(Task.id == tid, Task.workspace == p.workspace)):
                raise HTTPException(404, NOT_FOUND)
            return _result(db, p.workspace, tid)

    @router.post("/tasks/{tid}/transplant/preview")
    def transplant_preview(tid: str, data: TransplantRequest, p=Depends(principal)):
        # Immutable approved inputs. Release the read connection before matching.
        try:
            with sessions() as db:
                inputs = _preview_inputs(db, p.workspace, tid, data)
            return {**data.model_dump(), **transplant.preview(*inputs)}
        except (ValueError, RecursionError, OverflowError):
            raise HTTPException(409, "无法精确复核原补丁或目标快照，请检查版本与内容") from None

    @router.post("/tasks/{tid}/snapshot")
    def create(tid: str, data: Confirm, response: Response, p=Depends(principal)):
        if p.role != "developer":
            raise HTTPException(403, "仅开发者可生成快照")
        try:
            with sessions.begin() as db:
                result, code = _create(db, p, tid, data)
        except IntegrityError:
            raise HTTPException(409, "快照写入冲突，请刷新后重试") from None
        response.status_code = code
        return result

    return router
