"""Task lifecycle invariants shared by the API's mutation and query paths."""

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from . import quota, revisions
from .context_api import authorize_scope, historical
from .diagnostics import diagnosis
from .indexer import has_unsafe_controls, is_sensitive
from .sample import SAMPLE_PROMPT
from .store import (
    BudgetStop,
    Repo,
    RouteBinding,
    Task,
    TaskPins,
    TaskRetry,
    TaskRevision,
    TaskScope,
    append,
)


def task_views(db, rows):
    """Load retry and revision neighbours in a single tenant-scoped metadata query."""
    tasks = list(rows)
    if not tasks:
        return []
    workspace = tasks[0].workspace
    ids = [t.id for t in tasks]
    # Both link directions plus the receipt use primary/unique keys. Never fetch
    # source blobs, exclusions or complete task objects in this metadata query.
    source, next_link = aliased(TaskRetry), aliased(TaskRetry)
    parent, child = aliased(Task), aliased(Task)
    incoming, outgoing = aliased(TaskRevision), aliased(TaskRevision)
    prior, revised = aliased(Task), aliased(Task)
    metadata = db.execute(
        select(Task.id, parent.id, child.id, TaskScope.digest, prior.id, revised.id, BudgetStop)
        .select_from(Task)
        .outerjoin(BudgetStop, BudgetStop.task_id == Task.id)
        .outerjoin(TaskScope, TaskScope.task_id == Task.id)
        .outerjoin(source, source.child_id == Task.id)
        .outerjoin(parent, (parent.id == source.parent_id) & (parent.workspace == workspace))
        .outerjoin(next_link, next_link.parent_id == Task.id)
        .outerjoin(child, (child.id == next_link.child_id) & (child.workspace == workspace))
        .outerjoin(incoming, incoming.child_id == Task.id)
        .outerjoin(
            prior,
            (prior.id == incoming.parent_id)
            & (prior.workspace == workspace)
            & (prior.repo_id == Task.repo_id)
            & (prior.requested_by == Task.requested_by),
        )
        .outerjoin(outgoing, outgoing.parent_id == Task.id)
        .outerjoin(
            revised,
            (revised.id == outgoing.child_id)
            & (revised.workspace == workspace)
            & (revised.repo_id == Task.repo_id)
            & (revised.requested_by == Task.requested_by),
        )
        .where(Task.workspace == workspace, Task.id.in_(ids))
    )
    previous, following, receipts = {}, {}, {}
    links = {}
    stops = {}
    for tid, origin, successor, digest, revision_of, revision_id, stop in metadata:
        stops[tid] = stop
        links[tid] = {}
        if revision_of:
            links[tid]["revision_of"] = revision_of
        if revision_id:
            links[tid]["revision_id"] = revision_id
        previous[tid] = origin
        following[tid] = successor
        receipts[tid] = digest
    for t in tasks:
        if token := revisions.rejection(t):
            links[t.id]["rejection_digest"] = token
    return [
        dict(
            t.public(),
            **links[t.id],
            retry_of=previous.get(t.id),
            retry_id=following.get(t.id),
            diagnosis=diagnosis(t, stops[t.id]),
            context_digest=receipts.get(t.id),
        )
        for t in tasks
    ]


def task_view(db, task):
    return task_views(db, [task])[0]


def _origin(db, tid, p):
    task = db.scalar(select(Task).where(Task.id == tid, Task.workspace == p.workspace))
    if task is None:
        raise HTTPException(404, "记录不存在")
    if task.requested_by != p.actor:
        raise HTTPException(403, "仅任务发起人可操作")
    return task


def cancel(sessions, tid, p, reason):
    normalized = " ".join(reason.split())
    if has_unsafe_controls(reason) or is_sensitive(reason) or is_sensitive(normalized):
        raise HTTPException(422, "请移除原因中的凭据或控制字符")
    with sessions.begin() as db:
        # Write first. A worker may have advanced the event sequence before we acquired the row.
        task = db.scalar(
            update(Task)
            .where(
                Task.id == tid,
                Task.workspace == p.workspace,
                Task.requested_by == p.actor,
                Task.status.in_(("queued", "running")),
            )
            .values(status="cancelled", lease=None, lease_until=0)
            .returning(Task)
        )
        if task is None:
            task = _origin(db, tid, p)
            if task.status != "cancelled":
                raise HTTPException(409, "仅可取消排队中或执行中的任务")
        else:
            message = "发起人已取消任务"
            if normalized:
                message += "：" + normalized
            append(db, task, "cancelled", message)
        return task_view(db, task)


def _enqueue(db, cfg, p, data, key, retry_of, scope, revision_of):
    if data.mode == "remote" and not cfg.remote:
        raise HTTPException(409, "管理员尚未启用远程模型")
    if has_unsafe_controls(data.prompt) or is_sensitive(data.prompt):
        raise HTTPException(422, "需求中疑似含有凭据或控制字符，请移除后重试")
    if data.mode == "demo":
        # A replay needs no source deserialization on the admission path.
        repo = db.execute(
            select(Repo.id, Repo.sample).where(
                Repo.id == data.repo_id, Repo.workspace == p.workspace
            )
        ).one_or_none()
        if repo is None:
            raise HTTPException(404, "记录不存在")
        if not repo.sample or data.prompt != SAMPLE_PROMPT:
            raise HTTPException(422, "回放模式仅支持内置样例及其原始需求")
    task = Task(
        repo_id=data.repo_id,
        workspace=p.workspace,
        requested_by=p.actor,
        prompt=data.prompt,
        mode=data.mode,
        model=cfg.model if data.mode == "remote" else None,
        idem=key,
    )
    db.add(task)
    db.flush()
    if retry_of:
        db.add(TaskRetry(parent_id=retry_of, child_id=task.id))
    message = "重试任务已排队" if retry_of else "任务已排队"
    if revision_of:
        db.add(
            TaskRevision(
                parent_id=revision_of,
                child_id=task.id,
                rejection_digest=data.rejection_digest,
                base_revision=scope["revision"],
                child_scope=scope["digest"],
            )
        )
        message = "返修提案已排队"
    if data.mode == "remote":
        if retry_of or revision_of:
            # Resolve competing retry/revision keys before an empty balance masks a conflict.
            db.flush()
        quota.admit(db, task, cfg.call_limit(p.workspace))
        db.add(RouteBinding(task_id=task.id, route_id=cfg.route_id))
        db.add(
            TaskScope(
                task_id=task.id,
                digest=scope["digest"],
                excluded_paths=scope["excluded_paths"],
                provider=cfg.provider,
            )
        )
        if pins := scope.get("pinned_paths"):
            db.add(TaskPins(task_id=task.id, pinned_paths=pins))
            message += f" · 固定 {len(pins)} 个文件"
        message += f" · 已确认 {len(scope['inventory'])} 个候选文件 · 范围 {scope['digest'][:12]}"
    append(db, task, "queued", message)
    return task_view(db, task)


def submit(
    sessions, cfg, p, key, *, data=None, retry_of=None, confirm_remote=False, revision_of=None
):
    """The optional lineage link, task, route and initial event commit together."""
    try:
        with sessions.begin() as db:
            if revision_of:
                revisions.validate(db, _origin(db, revision_of, p), data)
            if retry_of:
                origin = _origin(db, retry_of, p)
                if origin.status not in ("failed", "cancelled"):
                    raise HTTPException(409, "仅可重试失败或已取消的任务")
                if origin.mode == "remote":
                    if not confirm_remote:
                        raise HTTPException(422, "请明确确认重新外发上下文及可能产生的费用")
                    binding = db.get(RouteBinding, retry_of)
                    if not binding or binding.route_id != cfg.route_id or origin.model != cfg.model:
                        raise HTTPException(409, "模型或服务地址已变更，请核对配置后新建任务")
                data = origin
            requested = (data.repo_id, data.prompt, data.mode)
            scope = authorize_scope(db, cfg, p, data, retry_of)
            return _enqueue(db, cfg, p, data, key, retry_of, scope, revision_of)
    except IntegrityError:
        # Replay only the exact same operation. PK(parent_id) arbitrates even different
        # keys racing from multiple browser tabs; the losing child rolls back entirely.
        with sessions() as db:
            old = db.scalar(
                select(Task).where(
                    Task.workspace == p.workspace, Task.requested_by == p.actor, Task.idem == key
                )
            )
            if old:
                view = task_view(db, old)
                link = db.scalar(select(TaskRevision).where(TaskRevision.child_id == old.id))
                if (
                    view.get("revision_of") == revision_of
                    and (link.parent_id if link else None) == revision_of
                    and view["retry_of"] == retry_of
                    and view["context_digest"] == (scope["digest"] if scope else None)
                    and (old.repo_id, old.prompt, old.mode) == requested
                ):
                    if scope:
                        # A matching digest column alone does not prove that the winning
                        # attempt still has its route and exact selection.
                        historical(db, old)
                    if revision_of:
                        parent = _origin(db, revision_of, p)
                        revisions.check_link(
                            parent, old, link, revisions.original(db, old), scope["digest"]
                        )
                    return view
                raise HTTPException(409, "幂等键已用于不同操作") from None
            if revision_of and db.get(TaskRevision, revision_of):
                raise HTTPException(409, revisions.DUPLICATE) from None
            if retry_of and db.get(TaskRetry, retry_of):
                raise HTTPException(409, "已有重试任务，请刷新后查看") from None
            raise
