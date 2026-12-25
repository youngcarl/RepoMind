"""Bounded external change requests. Preserve whitespace: a diff is not a chat prompt."""

import warnings
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import change_gate, external_diff, external_receipt, indexer, sandbox
from .snapshots import digest

Producer = Literal["cursor", "claude-code", "codex", "other"]
HASH = r"^[0-9a-f]{64}$"


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,32}$")
    revision: str = Field(pattern=HASH)
    producer: Producer
    prompt: str = Field(min_length=1, max_length=1500)
    patch: str = Field(min_length=1, max_length=sandbox.MAX_PATCH_BYTES)

    @field_validator("prompt")
    @classmethod
    def clean(cls, text):
        if not text.strip() or indexer.has_unsafe_controls(text) or indexer.is_sensitive(text):
            raise ValueError("说明为空或含有疑似凭据或控制字符")
        return text.strip()

    @field_validator("patch")
    @classmethod
    def bounded(cls, text):
        if len(text.encode()) > sandbox.MAX_PATCH_BYTES or indexer.is_sensitive(text):
            raise ValueError("补丁超过 64 KiB 或包含疑似凭据")
        return text


class Submit(Preview):
    ticket: str = Field(pattern=HASH)


def preview(repo, p, data, *, policy=None):
    """Pure preflight against the exact revision. Not a model request or a queued job."""
    if repo.workspace != p.workspace or repo.id != data.repo_id:
        raise HTTPException(404, "记录不存在")
    if repo.revision != data.revision or digest(repo.files) != data.revision:
        raise HTTPException(409, "基线快照已变化，请重新选择仓库")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            change = external_diff.normalize(repo.files, data.patch)
            checks = sandbox.verify(repo.files, change.updated, run_tests=False)
            gate = change_gate.assess(repo.files, change.updated, policy=policy)
    except (ValueError, OverflowError, SyntaxError, RecursionError):
        raise HTTPException(
            422, "无法核对补丁。请检查基线、文件路径、区块行号、换行和大小限制。"
        ) from None
    result = dict(
        repo_id=repo.id,
        revision=repo.revision,
        producer=data.producer,
        raw_sha256=external_receipt.fingerprint(data.patch),
        patch_sha256=external_receipt.fingerprint(change.patch),
        candidate_revision=digest(change.updated),
        diff=change.patch,
        paths=change.paths,
        checks=checks,
        gate=gate,
        submittable=gate["verdict"] in ("pass", "review")
        and not any(c["status"] == "failed" for c in checks),
    )
    return {**result, "ticket": external_receipt.ticket(p.workspace, p.actor, data.prompt, result)}


STALE = "外部提案与原始预览不符，请核对基线、检查记录和审批版本。"


def seal(task, row):
    return digest(
        [
            "import-record-v1",
            task.id,
            task.workspace,
            task.requested_by,
            task.repo_id,
            task.idem,
            task.mode,
            task.prompt,
            task.diff,
            task.summary,
            task.plan,
            task.checks,
            task.usage,
            task.refs,
            task.model,
            row.ticket,
            row.declaration,
            row.gate,
        ]
    )


def bind(task, result):
    from .store import ImportRecord

    row = ImportRecord(
        task_id=task.id,
        declaration=external_receipt.receipt(result),
        ticket=result["ticket"],
        gate=result["gate"],
    )
    row.seal = seal(task, row)
    return row


def inspect(db, task, repo, *, reassess=False, policy=None):
    """Replay the canonical change, not a claimed model conversation.

    Historic reports retain the policy used when submitted. Before approval,
    require the current policy to reproduce the same verdict and findings.
    """
    from .materialize import apply_patch
    from .store import ImportRecord

    row = db.get(ImportRecord, task.id)
    if not row or task.mode != "external" or not repo or repo.workspace != task.workspace:
        raise HTTPException(409, STALE)
    try:
        if (
            row.seal != seal(task, row)
            or repo.id != task.repo_id
            or digest(repo.files) != repo.revision
        ):
            raise ValueError
        updated = apply_patch(repo.files, task.diff)
        decl = row.declaration
        if not external_receipt.valid(
            decl, external_receipt.fingerprint(task.diff), digest(updated)
        ):
            raise ValueError
        payload = dict(
            repo_id=repo.id,
            revision=repo.revision,
            producer=decl["producer"],
            raw_sha256=decl["raw_sha256"],
            patch_sha256=decl["patch_sha256"],
            candidate_revision=decl["candidate_revision"],
            diff=task.diff,
            paths=sorted(sandbox.changed_paths(task.diff)),
            checks=task.checks,
            gate=row.gate,
            submittable=True,
        )
        if (
            digest(external_receipt.receipt(payload)) != digest(decl)
            or row.ticket
            != external_receipt.ticket(task.workspace, task.requested_by, task.prompt, payload)
            or task.model is not None
            or any(task.usage.values())
            or task.refs
        ):
            raise ValueError
        if task.status == "approved" and (task.review or {}).get("intake_digest") != digest(decl):
            raise ValueError
        if reassess:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if (
                    digest(sandbox.verify(repo.files, updated, run_tests=False))
                    != digest(task.checks)
                    or digest(change_gate.assess(repo.files, updated, policy=policy))
                    != decl["gate_sha256"]
                ):
                    raise ValueError
        return dict(payload, task_id=task.id)
    except (
        AttributeError,
        ValueError,
        TypeError,
        LookupError,
        OverflowError,
        SyntaxError,
        RecursionError,
    ):
        raise HTTPException(409, STALE) from None


def submit(sessions, p, key, data, *, policy=None):
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from .lifecycle import task_view
    from .store import ImportRecord, Repo, Task, append

    # Do not hold the SQLite writer lock during parsing. Snapshots are immutable;
    # the second short transaction confirms the revision before making it visible.
    query = select(Repo).where(Repo.id == data.repo_id, Repo.workspace == p.workspace)
    with sessions() as db:
        repo = db.scalar(query)
        if not repo:
            raise HTTPException(404, "记录不存在")
        result = preview(repo, p, data, policy=policy)
    if result["ticket"] != data.ticket:
        raise HTTPException(409, "预览已过期或输入已变化，请重新核对")
    if not result["submittable"]:
        raise HTTPException(409, "静态检查或风险规则阻止了该提案，请先修正补丁")
    try:
        with sessions.begin() as db:
            if db.get_bind().dialect.name == "sqlite":
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            current = db.scalar(query.with_for_update(read=True))
            if (
                not current
                or digest(current.files) != data.revision
                or current.revision != data.revision
            ):
                raise HTTPException(409, STALE)
            task = Task(
                workspace=p.workspace,
                requested_by=p.actor,
                repo_id=current.id,
                prompt=data.prompt,
                idem=key,
                mode="external",
                status="pending_review",
                summary=f"外部补丁 · 自报来源 {data.producer} · {len(result['paths'])} 个文件",
                plan=[
                    "核对基线并规范化补丁",
                    "静态检查与风险评估（未执行代码）",
                    "由独立评审人决定是否采用",
                ],
                diff=result["diff"],
                checks=result["checks"],
            )
            db.add(task)
            db.flush()
            db.add(bind(task, result))
            append(db, task, "imported", "外部补丁已核对基线，来源由提交人声明", result["paths"])
            append(db, task, "verified", "已做静态检查，未调用模型或运行提交的代码")
            append(db, task, "ready", "等待独立评审")
            return task_view(db, task)
    except IntegrityError:
        # The same key can also belong to remote/demo requests in this workspace.
        with sessions() as db:
            old = db.scalar(
                select(Task).where(
                    Task.workspace == p.workspace, Task.requested_by == p.actor, Task.idem == key
                )
            )
            if old is None:
                raise
            row = db.get(ImportRecord, old.id)
            if not row or row.ticket != data.ticket:
                raise HTTPException(409, "幂等键已用于不同操作") from None
            inspect(db, old, db.scalar(query))
            return task_view(db, old)


def capabilities(policy, *, can_submit):
    """Advertise protocol IDs and limits, never protected path names or token material."""
    from typing import get_args

    from . import __version__, change_gate_policy

    return {
        "schema": "repomind.capabilities/v1",
        "release": __version__,
        "intake": {
            "schema": "repomind.intake/v1",
            "producers": list(get_args(Producer)),
            "producer_verified": False,
            "formats": ["git-diff", "unified"],
            "can_submit": can_submit,
            "max_bytes": sandbox.MAX_PATCH_BYTES,
            "max_files": sandbox.MAX_CHANGED,
            "max_hunks": external_diff.MAX_HUNKS,
            "existing_only": True,
            "executes_source": False,
            "invokes_model": False,
        },
        "gate": {
            "schema": change_gate.SCHEMA,
            "policy_schema": change_gate_policy.SCHEMA,
            "policy_digest": digest(change_gate_policy.normalize(policy)),
            "verdicts": ["pass", "review", "block"],
        },
        "handoff": {"version": 2, "external_anchor": "intake_digest"},
    }
