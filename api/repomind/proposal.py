"""Read-only architecture check of a bound proposal, without creating a snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import TypedDict

from fastapi import HTTPException

from . import dependency_delta, indexer, revisions
from .sample import SAMPLE_FILES, SAMPLE_PROMPT
from .snapshots import Snapshot, digest

STALE = "提案、基线或变更依据无法核对，请刷新后检查记录。"
INVALID = "无法完整构建提案两侧的静态依赖图，请检查快照与索引限制。"


class ProposalDependencies(TypedDict):
    task_id: str
    repo_id: str
    revision: str
    patch_sha256: str
    candidate_revision: str
    changed: list[str]
    added: dependency_delta.Delta
    removed: dependency_delta.Delta


@dataclass(frozen=True)
class Proposal:
    task_id: str
    repo_id: str
    revision: str
    patch_sha256: str
    before: dict[str, str]
    after: dict[str, str]


def _review_matches(task, revision, patch):
    if task.status == "pending_review":
        return task.review is None
    review = task.review
    if (
        not isinstance(review, dict)
        or not review.get("actor")
        or review["actor"] == task.requested_by
        or not review.get("at")
    ):
        return False
    if task.status == "rejected":
        return review.get("decision") == "reject"
    return (
        task.status == "approved"
        and review.get("decision") == "approve"
        and review.get("base_revision") == revision
        and review.get("patch_sha256") == patch
    )


def prepare(db, task) -> Proposal:
    """Check authorization and historical bindings before crossing the session boundary."""
    repo = revisions.original(db, task)
    try:
        patch = sha256(task.diff.encode()).hexdigest()
        if (
            not task.diff
            or task.mode not in ("demo", "remote", "external")
            or not _review_matches(task, repo.revision, patch)
            or digest(repo.files) != repo.revision
            or (
                task.mode == "demo"
                and (not repo.sample or repo.files != SAMPLE_FILES or task.prompt != SAMPLE_PROMPT)
            )
        ):
            raise ValueError
        result = revisions.replay(db, task, repo, require_evidence=True)
        return Proposal(task.id, repo.id, repo.revision, patch, repo.files, result)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        raise HTTPException(409, STALE) from None
    except (
        KeyError,
        AttributeError,
        IndexError,
        TypeError,
        ValueError,
        RecursionError,
        OverflowError,
    ):
        raise HTTPException(409, STALE) from None


def _graph(files, revision):
    # Same parser on both sides: index upgrades must not masquerade as patch effects.
    # Drop chunks before processing the other tree; only edges enter the comparison.
    index = indexer.build_index(files)
    return dependency_delta.graph(Snapshot("", "", revision, files, index))


def analyze(proposal: Proposal) -> ProposalDependencies:
    """A candidate has a content digest, never a repository ID or an implicit approval."""
    try:
        before, after = proposal.before, proposal.after
        changed = sorted(path for path in before if before[path] != after[path])
        if not changed or before.keys() != after.keys():
            raise ValueError
        revision = digest(after)
        left = _graph(before, proposal.revision)
        right = _graph(after, revision)
        # RepoMind's canonical patches only edit existing files; no rename inference.
        return ProposalDependencies(
            task_id=proposal.task_id,
            repo_id=proposal.repo_id,
            revision=proposal.revision,
            patch_sha256=proposal.patch_sha256,
            candidate_revision=revision,
            changed=changed,
            added=dependency_delta.difference(right, left, {}),
            removed=dependency_delta.difference(left, right, {}),
        )
    except (KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError):
        raise HTTPException(409, INVALID) from None
