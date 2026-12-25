"""Tenant-scoped preview and admission rules. These paths never invoke a provider."""

from fastapi import HTTPException
from sqlalchemy import select

from . import disclosure, indexer
from .context_scope import prepare
from .sandbox import changed_paths
from .store import Repo, RouteBinding, load_scope


def _snapshot(db, repo_id, workspace):
    row = db.execute(
        select(Repo.id, Repo.workspace, Repo.revision, Repo.files).where(
            Repo.id == repo_id, Repo.workspace == workspace
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "记录不存在")
    return row


def prepare_preview(db, cfg, p, data):
    if not cfg.remote:
        raise HTTPException(409, "管理员尚未启用远程模型")
    if indexer.has_unsafe_controls(data.prompt) or indexer.is_sensitive(data.prompt):
        raise HTTPException(422, "需求中疑似含有凭据或控制字符，请移除后重试")
    repo = _snapshot(db, data.repo_id, p.workspace)
    try:
        result = prepare(
            files=repo.files,
            revision=repo.revision,
            repo_id=repo.id,
            workspace=p.workspace,
            actor=p.actor,
            prompt=data.prompt,
            provider=cfg.provider,
            model=cfg.model,
            route_id=cfg.route_id,
            excluded_paths=data.excluded_paths,
            pinned_paths=data.pinned_paths,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return result


def preview(db, cfg, p, data):
    return prepare_preview(db, cfg, p, data).preview


def historical(db, task, repo=None):
    return historical_prepared(db, task, repo).preview


def historical_prepared(db, task, repo=None):
    if task.mode != "remote":
        raise HTTPException(409, "回放任务未请求外发")
    binding = db.get(RouteBinding, task.id)
    receipt = load_scope(db, task.id)
    if repo is None:
        repo = _snapshot(db, task.repo_id, task.workspace)
    try:
        return disclosure.verified(task, repo, receipt, binding.route_id if binding else None)
    except ValueError:
        raise HTTPException(409, disclosure.CHANGED) from None


def patch_receipt(db, task, repo=None, *, reassess=False, policy=None):
    """Approval and export independently check the permitted edit surface."""
    from . import intake
    from .store import ImportRecord

    if task.mode == "external":
        if repo is None:
            repo = _snapshot(db, task.repo_id, task.workspace)
        report = intake.inspect(db, task, repo, reassess=reassess, policy=policy)
        return intake.external_receipt.receipt(report)
    if db.get(ImportRecord, task.id) is not None:
        raise HTTPException(409, intake.STALE)
    if task.mode != "remote":
        return None
    preview = historical(db, task, repo)
    try:
        paths = changed_paths(task.diff)
    except ValueError:
        raise HTTPException(409, "无法核对变更文件范围") from None
    if not paths or not set(paths).issubset(preview["inventory"]):
        raise HTTPException(409, "变更超出已确认的候选文件范围")
    return {
        field: preview[field]
        for field in (
            "digest",
            "revision",
            "model",
            "provider",
            "file_count",
            "excluded_paths",
            "inventory",
            "limits",
            "pinned_paths",
        )
        if field in preview
    }


def authorize_scope(db, cfg, p, data, retry_of):
    if data.mode != "remote":
        if not retry_of and data.model_fields_set.intersection(
            {"confirm_remote", "context_digest", "excluded_paths", "pinned_paths"}
        ):
            raise HTTPException(422, "回放任务不接受外发设置")
        return None
    if not cfg.remote:
        raise HTTPException(409, "管理员尚未启用远程模型")
    if retry_of:
        original = historical(db, data)
        if original["provider"] != cfg.provider:
            raise HTTPException(409, disclosure.CHANGED)
        return original
    if not data.confirm_remote or not data.context_digest:
        raise HTTPException(422, "请先预览并明确确认本次外发范围")
    result = preview(db, cfg, p, data)
    if result["digest"] != data.context_digest:
        raise HTTPException(409, disclosure.CHANGED)
    return result
