"""HTTP races against real transactions, scoped to a fresh workspace per test."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from threading import Barrier, Event

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PROMPT
from repomind.sandbox import validate_edits, verify
from repomind.snapshots import digest
from repomind.store import Derivation, Repo, Task, Trace, append, uid
from sqlalchemy import event, select

_BASE = digest(SAMPLE_FILES)
_EMPTY = {"derivation": None, "repo": None}


def race(*operations):
    gate = Barrier(len(operations), timeout=20)

    def run(operation):
        gate.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        requests = [pool.submit(run, op) for op in operations]
        return [req.result(timeout=45) for req in requests]


def committed(responses):
    """One creation, all other accepted requests replay the identical result."""
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200] * (len(responses) - 1) + [201]
    first = responses[0].json()
    assert all(response.json() == first for response in responses)
    return first


@dataclass
class Job:
    tid: str
    files: dict[str, str]
    checksum: str
    sealed: dict | None = None
    history: list | None = None

    @property
    def url(self):
        return "/api/tasks/" + self.tid


@dataclass
class Workspace:
    client: TestClient
    tenant: str
    rid: str
    keys: dict[str, str]

    @property
    def sessions(self):
        return self.client.app.state.sessions

    @contextmanager
    def after_statement(self, callback):
        # Engine-local listener: other tenants' clients and engines are never changed.
        with self.sessions() as db:
            engine = db.get_bind()
        event.listen(engine, "after_cursor_execute", callback)
        try:
            yield
        finally:
            event.remove(engine, "after_cursor_execute", callback)

    def auth(self, actor):
        return {"Authorization": "Bearer " + self.keys[actor]}

    def get(self, path):
        response = self.client.get(path, headers=self.auth("author"))
        assert response.status_code == 200, response.text
        return response.json()

    def task(self, *, approve=True, variant=False):
        # The sample is data only. Do not claim a queued task or run repository code.
        edits = SAMPLE_EDITS
        if variant:
            edits = [
                dict(item, after=item["after"].replace("每单至多一次", "每笔订单限一次"))
                for item in edits
            ]
        files, patch = validate_edits(SAMPLE_FILES, edits)
        job = Job(uid(), files, sha256(patch.encode()).hexdigest())
        with self.sessions.begin() as db:
            task = Task(
                id=job.tid,
                workspace=self.tenant,
                repo_id=self.rid,
                requested_by="author",
                mode="demo",
                idem=uid(),
                prompt=SAMPLE_PROMPT,
                status="pending_review",
                diff=patch,
                checks=verify(SAMPLE_FILES, files, run_tests=False),
            )
            db.add(task)
            db.flush()
            append(db, task, "ready", "等待审批")
        if approve:
            self.review(job)
        return job

    def review(self, job, decision="approve"):
        response = self.client.post(
            job.url + "/review",
            headers=self.auth("reviewer"),
            json={
                "decision": decision,
                "comment": "已核对差异与静态校验",
                "thread_revision": 0,
                "patch_sha256": job.checksum,
            },
        )
        assert response.status_code == 200, response.text
        job.sealed = response.json()
        if decision == "approve":
            assert job.sealed["review"]["patch_sha256"] == job.checksum
        job.history = self.get(job.url + "/events")
        assert [row["kind"] for row in job.history] == [
            "ready",
            "approved" if decision == "approve" else "rejected",
        ]

    def derive(self, job, actor="author", **overrides):
        return self.client.post(
            job.url + "/snapshot",
            headers=self.auth(actor),
            json={"patch_sha256": job.checksum, "base_revision": _BASE, **overrides},
        )

    def audit(self, *branches):
        """Match each committed edge to its head, including the negative space (no orphans)."""
        expected = {}
        ids = {self.rid}
        for job, result in branches:
            assert self.get(job.url) == job.sealed
            assert self.get(job.url + "/events") == job.history
            assert self.get(job.url + "/snapshot") == result
            if result == _EMPTY:
                continue
            head, edge = result["repo"], result["derivation"]
            assert head["id"] not in ids and head["sample"] is False
            assert head["revision"] == digest(job.files)
            assert edge["created_at"]
            assert edge == {
                "task_id": job.tid,
                "base_id": self.rid,
                "head_id": head["id"],
                "base_name": "snapshot-base",
                "head_name": head["name"],
                "base_revision": _BASE,
                "head_revision": head["revision"],
                "patch_sha256": job.checksum,
                "created_by": "author",
                "created_at": edge["created_at"],
                "changed_paths": sorted(p for p in job.files if job.files[p] != SAMPLE_FILES[p]),
            }
            assert self.get(f"/api/repos/{head['id']}/lineage") == {
                "ancestors": [edge],
                "children": [],
                "ancestors_truncated": False,
                "children_truncated": False,
            }
            ids.add(head["id"])
            expected[job.tid] = edge

        root = self.get(f"/api/repos/{self.rid}/lineage")
        assert (
            not root["ancestors"]
            and not root["ancestors_truncated"]
            and not root["children_truncated"]
        )
        assert len(root["children"]) == len(expected)
        assert {edge["task_id"]: edge for edge in root["children"]} == expected
        assert {repo["id"] for repo in self.get("/api/repos")} == ids
        with self.sessions() as db:
            repos = {r.id: r for r in db.scalars(select(Repo).where(Repo.workspace == self.tenant))}
            assert repos.keys() == ids
            base = repos[self.rid]
            assert base.files == SAMPLE_FILES and base.revision == _BASE and base.sample
            assert digest(base.graph) == digest(build_index(SAMPLE_FILES))
            edges = db.scalars(select(Derivation).where(Derivation.base_id == self.rid))
            assert {e.task_id: e.head_id for e in edges} == {
                k: v["head_id"] for k, v in expected.items()
            }
            for job, result in branches:
                task = db.get(Task, job.tid)
                assert task.seq == 2 and task.repo_id == self.rid
                rows = db.scalars(select(Trace).where(Trace.task_id == job.tid).order_by(Trace.seq))
                assert [row.public() for row in rows] == job.history
                if result == _EMPTY:
                    assert db.get(Derivation, job.tid) is None
                    continue
                head = repos[result["repo"]["id"]]
                assert head.files == job.files and head.public() == result["repo"]
                assert digest(head.graph) == digest(build_index(job.files))


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(
                not os.getenv("REPOMIND_TEST_PG"),
                reason="set REPOMIND_TEST_PG to disposable PostgreSQL",
            ),
        ),
    ]
)
def ws(request, tmp_path):
    if request.param == "postgres":
        url = os.environ["REPOMIND_TEST_PG"]
        assert url.startswith("postgresql+psycopg://")
    else:
        url = f"sqlite:///{tmp_path}/snapshot.db"
    tenant, rid = "snapshot-" + uid(), uid()
    keys = {actor: uid() for actor in ("author", "peer", "reviewer")}
    cfg = Config(
        database=url,
        demo=False,
        embedded=False,
        keys={
            token: Principal(tenant, actor, "reviewer" if actor == "reviewer" else "developer")
            for actor, token in keys.items()
        },
    )
    with TestClient(create_app(cfg)) as client:
        workspace = Workspace(client, tenant, rid, keys)
        with workspace.sessions.begin() as db:
            db.add(
                Repo(
                    id=rid,
                    workspace=tenant,
                    name="snapshot-base",
                    sample=True,
                    revision=_BASE,
                    files=SAMPLE_FILES,
                    graph=build_index(SAMPLE_FILES),
                )
            )
        yield workspace


def test_six_simultaneous_derivations_create_one_head_and_replay(ws):
    job = ws.task()
    assert ws.get(job.url + "/snapshot") == _EMPTY
    result = committed(race(*[partial(ws.derive, job)] * 6))
    replay = ws.derive(job)
    assert replay.status_code == 200 and replay.json() == result
    ws.audit((job, result))


def test_transplant_never_borrows_or_changes_parallel_derivation(ws):
    # A target is an independent approved branch. An overlapping edit conflicts
    # even while another request derives the source change on its original base.
    first = ws.task()
    branch = ws.task(variant=True)
    target = ws.derive(branch).raise_for_status().json()
    body = dict(
        base_revision=_BASE,
        patch_sha256=first.checksum,
        target_id=target["repo"]["id"],
        target_revision=target["repo"]["revision"],
    )

    def trial(actor):
        return (
            ws.client.post(first.url + "/transplant/preview", json=body, headers=ws.auth(actor))
            .raise_for_status()
            .json()
        )

    result, *previews = race(
        partial(ws.derive, first),
        *(partial(trial, actor) for actor in ["reviewer", "author", "peer"] * 2),
    )
    actual = result.raise_for_status().json()
    assert result.status_code == 201 and actual["repo"]["id"] != body["target_id"]
    assert all(r == previews[0] for r in previews)
    assert previews[0]["status"] == "conflict" and not previews[0]["diff"]
    assert previews[0]["result_revision"] is None
    assert trial("author") == previews[0]
    body.update(target_id=actual["repo"]["id"], target_revision=actual["repo"]["revision"])
    assert trial("reviewer")["status"] == "already_applied"
    ws.audit((first, actual), (branch, target))


def test_invalid_digests_and_nonauthors_cannot_create_or_borrow_a_replay(ws):
    job = ws.task()
    bad_patch = partial(ws.derive, job, patch_sha256="0" * 64)
    bad_base = partial(ws.derive, job, base_revision="f" * 64)
    peer = partial(ws.derive, job, actor="peer")
    reviewer = partial(ws.derive, job, actor="reviewer")
    invalid = [bad_patch, bad_base, peer, reviewer]
    good = partial(ws.derive, job)
    responses = race(*invalid, good, good)
    assert [r.status_code for r in responses[:4]] == [409, 409, 403, 403]
    result = committed(responses[4:])
    assert [r.status_code for r in race(*invalid)] == [409, 409, 403, 403]
    ws.audit((job, result))


def test_branches_are_keyed_by_approved_task_not_base_or_patch(ws):
    jobs = [ws.task(), ws.task(), ws.task(variant=True)]
    assert jobs[0].checksum == jobs[1].checksum != jobs[2].checksum
    responses = race(*(partial(ws.derive, job) for job in jobs * 2))
    results = [committed(responses[i :: len(jobs)]) for i in range(len(jobs))]
    ws.audit(*zip(jobs, results, strict=True))


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_only_a_committed_approval_can_authorize_a_concurrent_derivation(ws, decision):
    job = ws.task(approve=False)
    assert ws.derive(job).status_code == 409
    _, *responses = race(partial(ws.review, job, decision), *[partial(ws.derive, job)] * 5)
    accepted = [r for r in responses if r.status_code != 409]
    if decision == "reject":
        assert not accepted
        assert ws.derive(job).status_code == 409
        ws.audit((job, _EMPTY))
        return
    if not accepted:
        # All contenders may have serialized before the approval transaction.
        ws.audit((job, _EMPTY))
    result = committed([*accepted, ws.derive(job)])
    ws.audit((job, result))


def test_read_straddling_first_commit_never_reports_a_corrupt_snapshot(ws):
    """Release a reader after its initial lookup has run but before it consumes the result."""
    job = ws.task()
    queried, resume = Event(), Event()

    def pause_first_read(conn, cursor, statement, parameters, context, executemany):
        if not queried.is_set() and Derivation.__tablename__ in statement:
            queried.set()
            assert resume.wait(timeout=30)

    with ws.after_statement(pause_first_read), ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(ws.get, job.url + "/snapshot")
        try:
            assert queried.wait(timeout=20)
            created = committed([ws.derive(job)])
        finally:
            resume.set()
        # Either database snapshot is valid. A transient 409 or a half-edge is not.
        assert reader.result(timeout=20) in (_EMPTY, created)
    ws.audit((job, created))


def test_late_transaction_failure_rolls_back_head_and_allows_same_request(ws):
    job = ws.task()
    inserted = []

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if context.isinsert and context.compiled.statement.table.name == Derivation.__tablename__:
            inserted.append(True)
            raise RuntimeError("synthetic interruption before commit")

    with ws.after_statement(interrupt):
        with pytest.raises(RuntimeError, match="synthetic interruption before commit"):
            ws.derive(job)
    assert inserted == [True]
    ws.audit((job, _EMPTY))
    result = committed([ws.derive(job), ws.derive(job)])
    ws.audit((job, result))
