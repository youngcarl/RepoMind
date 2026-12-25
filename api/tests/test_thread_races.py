"""Exercise the task-wide review fence through real HTTP handlers and database sessions."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from repomind.anchors import changed_lines
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PROMPT
from repomind.sandbox import validate_edits, verify
from repomind.snapshots import digest
from repomind.store import Repo, ReviewEvent, Task, Trace, append, uid
from sqlalchemy import select

_REVIEWERS = [f"reviewer-{i}" for i in range(6)]
_SETTLED = ["open", "reply", "resolve"]
_TRACE = {"open": "thread_opened", "reply": "thread_replied", "resolve": "thread_resolved"}


def race(*operations):
    gate = Barrier(len(operations), timeout=20)

    def run(operation):
        gate.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(run, operation) for operation in operations]
        return [future.result(timeout=45) for future in futures]


def winner(responses):
    statuses = [r.status_code for r in responses]
    assert sorted(statuses) == [200] + [409] * (len(statuses) - 1), statuses
    return statuses.index(200)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@dataclass
class Board:
    client: TestClient
    tid: str
    keys: dict[str, str]
    patch: str
    anchors: list[tuple[str, str, int]]

    def get(self, suffix):
        return self.client.get(
            f"/api/tasks/{self.tid}{suffix}",
            headers={"Authorization": f"Bearer {self.keys['author']}"},
        )

    def view(self):
        return ok(self.get("/threads"))

    def post(self, actor, suffix, **data):
        return self.client.post(
            f"/api/tasks/{self.tid}{suffix}",
            headers={"Authorization": f"Bearer {self.keys[actor]}"},
            json=data,
        )

    def write(self, view, action, i=0, thread=0):
        version = {k: view[k] for k in ("patch_sha256", "revision")}
        if action == "open":
            path, side, line = self.anchors[i]
            return self.post(
                _REVIEWERS[i],
                "/threads",
                **version,
                path=path,
                side=side,
                line=line,
                body=f"请核对边界 {i}",
            )
        suffix = f"/threads/{view['threads'][thread]['id']}/{action}"
        if action == "reply":
            return self.post("author", suffix, **version, body=f"已检查边界 {i}")
        assert action == "resolve"
        return self.post(_REVIEWERS[i], suffix, **version)

    def review(self, revision=None, i=0, decision="approve"):
        binding = {} if revision is None else {"thread_revision": revision}
        return self.post(
            _REVIEWERS[i], "/review", decision=decision, comment=f"代码评审意见 {i}", **binding
        )

    def audit(self, view, actions, status="pending_review"):
        """No phantom public traces or private events from a losing transaction."""
        assert self.view() == view
        assert view["revision"] == len(actions)
        expected = ["ready", *(_TRACE[a] for a in actions)]
        if status != "pending_review":
            expected.append(status)
        with self.client.app.state.sessions() as db:
            task = db.get(Task, self.tid)
            assert task.status == status and task.diff == self.patch
            assert task.seq == len(expected)
            rows = db.scalars(select(Trace).where(Trace.task_id == self.tid).order_by(Trace.seq))
            traces = [row.public() for row in rows]
            assert [t["kind"] for t in traces] == expected
            assert [t["seq"] for t in traces] == list(range(1, task.seq + 1))
            events = db.scalars(
                select(ReviewEvent)
                .where(ReviewEvent.task_id == self.tid)
                .order_by(ReviewEvent.revision)
            )
            assert [(e.revision, e.action, e.patch_sha256) for e in events] == [
                (n, action, view["patch_sha256"]) for n, action in enumerate(actions, 1)
            ]
            if status == "approved" and actions:
                assert task.review["thread_revision"] == len(actions)
                assert task.review["thread_digest"] == digest(view)
            if status == "pending_review":
                assert task.review is None
        assert ok(self.get("/events")) == traces
        patch = self.get("/patch")
        if status == "approved":
            assert patch.status_code == 200 and patch.content == self.patch.encode()
        else:
            assert patch.status_code == 409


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
def board(request, tmp_path):
    if request.param == "postgres":
        url = os.environ["REPOMIND_TEST_PG"]
        assert url.startswith("postgresql+psycopg://")
    else:
        url = f"sqlite:///{tmp_path}/threads.db"
    tenant = "threads-" + uid()
    keys = {actor: uid() for actor in ["author", *_REVIEWERS]}
    principals = {
        token: Principal(tenant, actor, "developer" if actor == "author" else "reviewer")
        for actor, token in keys.items()
    }
    cfg = Config(database=url, demo=False, embedded=False, keys=principals)
    updated, patch = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    # Exercise both deletion and insertion anchors. Never execute the sample or drain a queue.
    anchors = sorted(changed_lines(patch), key=lambda a: (a[1] != "old", a))
    assert {side for _, side, _ in anchors[:6]} == {"old", "new"}
    tid, rid = uid(), uid()
    with TestClient(create_app(cfg)) as client:
        with client.app.state.sessions.begin() as db:
            db.add(
                Repo(
                    id=rid,
                    workspace=tenant,
                    name="thread-fixture",
                    sample=True,
                    revision=digest(SAMPLE_FILES),
                    files=SAMPLE_FILES,
                    graph=build_index(SAMPLE_FILES),
                )
            )
            db.flush()
            task = Task(
                id=tid,
                workspace=tenant,
                repo_id=rid,
                requested_by="author",
                mode="demo",
                idem=uid(),
                prompt=SAMPLE_PROMPT,
                status="pending_review",
                diff=patch,
                checks=verify(SAMPLE_FILES, updated, run_tests=False),
            )
            db.add(task)
            db.flush()
            append(db, task, "ready", "等待独立评审")
        result = Board(client, tid, keys, patch, anchors)
        assert result.view() == {
            "revision": 0,
            "threads": [],
            "patch_sha256": sha256(patch.encode()).hexdigest(),
        }
        yield result


def test_six_writers_per_revision_only_commit_one_mutation(board):
    view = board.view()
    winners = []
    for revision, action in enumerate(_SETTLED, 1):
        responses = race(*(partial(board.write, view, action, i) for i in range(6)))
        i = winner(responses)
        winners.append(i)
        view = ok(responses[i])
        assert view["revision"] == revision and board.view() == view
    (thread,) = view["threads"]
    opened, replied, resolved = winners
    assert (thread["path"], thread["side"], thread["line"]) == board.anchors[opened]
    assert [(m["actor"], m["role"], m["body"]) for m in thread["messages"]] == [
        (_REVIEWERS[opened], "reviewer", f"请核对边界 {opened}"),
        ("author", "developer", f"已检查边界 {replied}"),
    ]
    assert thread["resolved_by"] == _REVIEWERS[resolved] and thread["resolved_at"]
    responses = race(*(partial(board.review, view["revision"], i) for i in range(6)))
    approved = winner(responses)
    assert ok(board.get(""))["review"]["actor"] == _REVIEWERS[approved]
    board.audit(view, _SETTLED, "approved")


@pytest.mark.parametrize("settled", [False, True], ids=["empty", "resolved"])
@pytest.mark.parametrize("order", ["race", "approve-first", "open-first"])
def test_approval_and_new_blocker_are_mutually_exclusive(board, settled, order):
    view = board.view()
    history = _SETTLED if settled else []
    for action in history:
        view = ok(board.write(view, action))
    # Legacy approvals without a revision may only win while there is no history.
    approve = partial(board.review, view["revision"] if settled else None)
    create = partial(board.write, view, "open", 1)
    if order == "race":
        responses = race(approve, create)
    elif order == "approve-first":
        responses = [approve(), create()]
    else:
        responses = [create(), approve()][::-1]
    i = winner(responses)
    if i == 0:
        assert order != "open-first"
        board.audit(view, history, "approved")
    else:
        assert order != "approve-first"
        pending = ok(responses[i])
        assert pending["threads"][-1]["resolved_by"] is None
        assert board.review(pending["revision"]).status_code == 409
        board.audit(pending, [*history, "open"])


def test_approval_cannot_borrow_an_inflight_resolution(board):
    view = ok(board.write(board.view(), "open"))
    view = ok(board.write(view, "reply"))
    responses = race(partial(board.review, view["revision"]), partial(board.write, view, "resolve"))
    assert winner(responses) == 1
    resolved = ok(responses[1])
    for stale in [None, view["revision"]]:
        assert board.review(stale).status_code == 409
    board.audit(resolved, _SETTLED)
    ok(board.review(resolved["revision"]))
    board.audit(resolved, _SETTLED, "approved")


def test_revision_fences_replies_even_on_distinct_threads(board):
    view = ok(board.write(board.view(), "open"))
    view = ok(board.write(view, "open", 1))
    responses = race(*(partial(board.write, view, "reply", i, i) for i in range(2)))
    i = winner(responses)
    pending = ok(responses[i])
    assert len(pending["threads"][i]["messages"]) == 2
    assert len(pending["threads"][1 - i]["messages"]) == 1
    current = ok(board.write(pending, "reply", 1 - i, 1 - i))
    assert all(len(t["messages"]) == 2 for t in current["threads"])
    board.audit(current, ["open", "open", "reply", "reply"])


def test_rejection_never_allows_a_later_reply(board):
    view = ok(board.write(board.view(), "open"))
    reject, reply = race(
        partial(board.review, decision="reject"), partial(board.write, view, "reply")
    )
    assert reject.status_code == 200 and reply.status_code in {200, 409}
    actions = ["open"]
    if reply.status_code == 200:
        view = ok(reply)
        actions.append("reply")
    assert board.write(view, "reply").status_code == 409
    assert board.write(view, "open", 1).status_code == 409
    board.audit(view, actions, "rejected")
