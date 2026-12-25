"""A revision is a new proposal, not a retry and never an implicit disclosure."""

from __future__ import annotations

from hashlib import sha256
from unicodedata import normalize

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import defer

from . import context_api, discussions, evidence, materialize, sandbox
from .snapshots import digest
from .store import EvidenceReceipt, Repo, Task, TaskRevision, TaskScope

STALE = "驳回记录、提案或快照已变化，请刷新后重新核对。"
DUPLICATE = "该提案已有返修任务，请刷新后查看。"


def rejection(task):
    """Optimistic confirmation of the exact rejected task; never sent to a model."""
    review = task.review
    if not (
        task.status == "rejected"
        and task.mode == "remote"
        and task.diff
        and isinstance(review, dict)
        and review.get("decision") == "reject"
        and review.get("at")
        and review.get("comment")
        and review.get("actor")
        and review["actor"] != task.requested_by
    ):
        return None
    return digest(
        [
            "revision-v1",
            task.workspace,
            task.repo_id,
            task.id,
            task.requested_by,
            task.prompt,
            task.diff,
            review,
        ]
    )


def original(db, task):
    repo = db.scalar(
        select(Repo)
        .where(Repo.id == task.repo_id, Repo.workspace == task.workspace)
        .options(defer(Repo.graph))
    )
    if not repo:
        raise HTTPException(404, "记录不存在")
    return repo


def replay(db, task, repo, *, require_evidence=False):
    """Apply a verified diff in memory; legacy revision comparisons predate evidence."""
    if not task.diff:
        raise HTTPException(409, "提案尚无可比较的差异。")
    context_api.patch_receipt(db, task, repo)
    checksum = sha256(task.diff.encode()).hexdigest()
    proof = db.get(EvidenceReceipt, task.id)
    if task.mode == "external":
        # patch_receipt above checks ImportRecord instead. A purported model
        # trace would misrepresent an external change, so reject mixed proofs.
        if proof is not None:
            raise HTTPException(409, STALE)
    elif require_evidence and proof is None:
        raise HTTPException(409, STALE)
    if proof and (proof.patch_sha256 != checksum or proof.seal != evidence.checksum(task, proof)):
        raise HTTPException(409, STALE)
    if task.status == "approved":
        discussions.export_summary(db, task)
    elif task.status == "rejected":
        # Unresolved discussions are legitimate on rejection, but their anchors
        # still have to belong to the original diff. Never pass messages on.
        discussions.snapshot(db, task, audit=True)
    try:
        return materialize.apply_patch(repo.files, task.diff)
    except (ValueError, RecursionError, OverflowError):
        raise HTTPException(409, STALE) from None


def _content(prompt):
    # Match the editor: changes only to whitespace or Unicode composition
    # do not turn the same request into a new review proposal.
    return "".join(normalize("NFC", prompt).split())


def validate(db, parent, data):
    key = rejection(parent)
    if not key or data.rejection_digest != key:
        raise HTTPException(409, STALE)
    if data.mode != "remote" or parent.repo_id != data.repo_id:
        raise HTTPException(422, "返修须在原快照上重新发起远程任务。")
    if _content(parent.prompt) == _content(data.prompt):
        raise HTTPException(422, "请对原需求做实质修改，明确本次返修目标。")
    replay(db, parent, original(db, parent))


def check_link(parent, child, link, repo, scope):
    if (
        parent.status != "rejected"
        or child.mode != "remote"
        or parent.repo_id != child.repo_id
        or parent.requested_by != child.requested_by
        or _content(parent.prompt) == _content(child.prompt)
        or link.rejection_digest != rejection(parent)
        or link.base_revision != repo.revision
        or link.child_scope != scope
    ):
        raise HTTPException(409, STALE)


def changes(base, previous, current):
    """Compare two independently materialized outputs, never a patch of a patch."""
    paths = []
    chunks = []
    total = 0
    for path in sorted(base):
        old, new = previous[path], current[path]
        if old == new == base[path]:
            continue
        if old == new:
            status = "retained"
        elif old == base[path]:
            status = "added"
        elif new == base[path]:
            status = "dropped"
        else:
            status = "modified"
        paths.append({"path": path, "status": status})
        if old == new:
            continue
        # Up to four changed paths per proposal, eight in the union. Never
        # display a partial result as if it were complete.
        try:
            _, delta = sandbox._patch({path: old}, {path: new})
            total += len(delta.encode())
            if total <= sandbox.MAX_PATCH_BYTES:
                chunks.append(delta)
        except (ValueError, RecursionError, OverflowError):
            total = sandbox.MAX_PATCH_BYTES + 1
    omitted = total > sandbox.MAX_PATCH_BYTES
    return dict(paths=paths, diff="" if omitted else "".join(chunks), omitted=omitted)


def compare(db, child):
    pair = db.execute(
        select(TaskRevision, Task)
        .join(Task, Task.id == TaskRevision.parent_id)
        .where(TaskRevision.child_id == child.id, Task.workspace == child.workspace)
    ).one_or_none()
    if not pair:
        raise HTTPException(404, "记录不存在")
    link, parent = pair
    repo = original(db, child)
    scope = db.get(TaskScope, child.id)
    check_link(parent, child, link, repo, scope.digest if scope else None)
    previous = replay(db, parent, repo)
    current = replay(db, child, repo)
    return dict(
        parent_id=parent.id,
        child_id=child.id,
        revision=repo.revision,
        prior_sha256=sha256(parent.diff.encode()).hexdigest(),
        current_sha256=sha256(child.diff.encode()).hexdigest(),
        **changes(repo.files, previous, current),
    )
