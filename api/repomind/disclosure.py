"""Bind the exact disclosure reviewed by an author to a particular immutable attempt."""

from .context_scope import Prepared, prepare

CHANGED = "外发范围或快照已变化，请重新预览并新建任务"


def verified(task, repo, receipt, route_id) -> Prepared:
    """Recreate rather than trust mutable task metadata or an obsolete cached index."""
    if (
        receipt is None
        or not route_id
        or getattr(receipt, "pinned_paths", []) is None
        or receipt.task_id != task.id
        or repo is None
        or task.repo_id != repo.id
        or task.workspace != repo.workspace
        or task.mode != "remote"
        or not task.model
    ):
        raise ValueError(CHANGED)
    result = prepare(
        files=repo.files,
        revision=repo.revision,
        repo_id=repo.id,
        workspace=task.workspace,
        actor=task.requested_by,
        prompt=task.prompt,
        provider=receipt.provider,
        model=task.model,
        route_id=route_id,
        excluded_paths=receipt.excluded_paths,
        pinned_paths=getattr(receipt, "pinned_paths", []),
    )
    if result.preview["digest"] != receipt.digest:
        raise ValueError(CHANGED)
    return result


def sample_context(cfg, repo, task):
    """Prepare the only CLI live probe. It can never receive imported files or arbitrary prompts."""
    from types import SimpleNamespace

    from .sample import SAMPLE_FILES, SAMPLE_PROMPT
    from .snapshots import digest

    if not repo.sample or repo.files != SAMPLE_FILES or task.prompt != SAMPLE_PROMPT:
        raise ValueError("命令行探针只允许固定样例")
    repo.id = task.repo_id = "sample"
    repo.workspace = task.workspace = "fixture"
    repo.revision = digest(repo.files)
    task.id = "sample-probe"
    task.requested_by = "fixture"
    scope = prepare(
        files=repo.files,
        revision=repo.revision,
        repo_id=repo.id,
        workspace=repo.workspace,
        actor=task.requested_by,
        prompt=task.prompt,
        provider=cfg.provider,
        model=cfg.model,
        route_id=cfg.route_id,
        excluded_paths=[],
    )
    task.scope = SimpleNamespace(
        task_id=task.id, provider=cfg.provider, excluded_paths=[], digest=scope.preview["digest"]
    )
