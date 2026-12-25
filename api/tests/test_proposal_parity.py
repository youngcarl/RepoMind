"""Candidate replay must match a subsequent comparison of the same materialized trees."""

from hashlib import sha256
from itertools import combinations

import pytest
from fastapi import HTTPException
from repomind import dependency_delta, indexer, materialize, proposal, sandbox
from repomind.snapshots import Snapshot, digest

from scripts.dependency_sample import BASE, HEAD

CHANGES = {
    "worker/retry.py": ("import worker.ingest\n\n" + BASE["worker/retry.py"], 1, 3, 0, 0),
    "ui/panel.ts": (HEAD["ui/panel.ts"], 0, 0, 1, 1),
    "rules/receipt.py": (HEAD["rules/receipt.py"], 1, 0, 0, 0),
    "worker/runner.py": (BASE["worker/runner.py"] + "# stable\n", 0, 0, 0, 0),
}


def snapshot(files):
    return Snapshot("repo", "test", digest(files), files, indexer.build_index(files))


@pytest.mark.parametrize("paths", [p for n in range(1, 5) for p in combinations(CHANGES, n)])
def test_mixed_proposals_against_materialized_snapshots(paths):
    updated, patch = sandbox.validate_edits(
        BASE, [dict(path=p, before=BASE[p], after=CHANGES[p][0]) for p in paths]
    )
    result = proposal.analyze(
        proposal.Proposal(
            "task",
            "repo",
            digest(BASE),
            sha256(patch.encode()).hexdigest(),
            BASE,
            materialize.apply_patch(BASE, patch),
        )
    )
    comparison = dependency_delta.compare(snapshot(BASE), snapshot(updated))
    assert result["candidate_revision"] == digest(updated)
    assert result["changed"] == sorted(paths)
    assert all(result[key] == comparison[key] for key in ("added", "removed"))
    assert [
        result[side][stat] for side in ("added", "removed") for stat in ("edge_count", "pair_count")
    ] == [sum(CHANGES[path][i] for path in paths) for i in range(1, 5)]


@pytest.mark.parametrize("problem", ["unchanged", "rename", "stale", "symbols"])
def test_no_partial_or_incomparable_graphs(problem):
    files = {f"part{i}.py": "def f(): pass\n" * 1500 for i in range(4)}
    result = dict(files)
    revision = digest(files)
    if problem == "rename":
        result["next.py"] = result.pop("part1.py")
    elif problem == "stale":
        revision = "0" * 64
        result["part0.py"] = "import part1\n"
    elif problem == "symbols":
        result["part1.py"] += "def one_too_many(): pass\n"
    with pytest.raises(HTTPException) as error:
        proposal.analyze(proposal.Proposal("task", "repo", revision, "c" * 64, files, result))
    assert error.value.status_code == 409 and error.value.detail == proposal.INVALID
