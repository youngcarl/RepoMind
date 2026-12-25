"""Role-based actionable work, stable keyset paging and bounded queries on both databases."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.anchors import changed_lines
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.sandbox import validate_edits, verify
from repomind.snapshots import digest
from repomind.store import Repo, Task, append, uid
from repomind.worker import work_once
from sqlalchemy import event, update
from sqlalchemy.orm import sessionmaker, with_loader_criteria

_INBOX = "/api/inbox"
_TASKS = "/api/tasks"
_KEYS = {name: uid() for name in ("author", "peer", "reviewer", "other", "self", "foreign")}
_FIELDS = {
    "task_id",
    "repo_id",
    "repo_name",
    "requested_by",
    "created_at",
    "updated_at",
    "mode",
    "kind",
    "thread_id",
    "reply_count",
    "resolve_count",
}
_COUNTS = dict(review=0, reply=0, resolve=0, revise=0)
_DATE = "2026-01-01T12:00:00.000000+00:00"
_FILES = {"stock.py": "def remaining(stock, held):\n    return stock - held\n"}
_UPDATED, _PATCH = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
_ANCHORS = sorted(changed_lines(_PATCH))
_CHECKS = verify(SAMPLE_FILES, _UPDATED, run_tests=False)
_PRIVATE = "PRIVATE_INBOX_8117"


def auth(actor, key=None):
    return {"Authorization": "Bearer " + _KEYS[actor], **({"Idempotency-Key": key} if key else {})}


def ok(response, code=200):
    assert response.status_code == code, response.text
    return response.json()


def ids(page):
    return [item["task_id"] for item in page["items"]]


@dataclass
class Lab:
    client: TestClient
    cfg: Config
    sessions: sessionmaker
    repos: list[str]

    def page(self, actor="reviewer", **params):
        response = self.client.get(_INBOX, headers=auth(actor), params=params)
        page = ok(response)
        assert (
            set(page) == {"counts", "items", "next_cursor"}
            and set(page["counts"]) == _COUNTS.keys()
        )
        assert _PRIVATE not in response.text and self.cfg.base_url not in response.text
        assert "shop/pricing.py" not in response.text
        assert all(set(row) == _FIELDS for row in page["items"])
        assert len(ids(page)) == len(set(ids(page)))
        return page

    def check(self, actor, kind=None, *, tid=None, thread=None, replies=0, resolves=0):
        page = self.page(actor)
        assert page["next_cursor"] is None
        assert page["counts"] == {**_COUNTS, **({kind: 1} if kind else {})}
        if kind is None:
            assert not page["items"]
            return
        (row,) = page["items"]
        assert (row["kind"], row["task_id"], row["thread_id"]) == (kind, tid, thread)
        assert (row["reply_count"], row["resolve_count"]) == (replies, resolves)

    def pending(self, repo=0, actor="Alice", at=_DATE):
        tid = uid()
        workspace = self.cfg.keys[_KEYS["foreign" if repo == 2 else "author"]].workspace
        with self.sessions.begin() as db:
            task = Task(
                id=tid,
                workspace=workspace,
                repo_id=self.repos[repo],
                requested_by=actor,
                mode="demo",
                idem=uid(),
                prompt=_PRIVATE,
                status="pending_review",
                created_at=at,
                diff=_PATCH,
                checks=_CHECKS,
                summary=_PRIVATE,
                refs=[{"path": _PRIVATE}],
            )
            db.add(task)
            db.flush()
            append(db, task, "ready", _PRIVATE)
        return tid

    def change(self, tid, action, i=0):
        url = f"{_TASKS}/{tid}/threads"
        state = ok(self.client.get(url, headers=auth("author")))
        body = {k: state[k] for k in ("revision", "patch_sha256")}
        if action == "open":
            path, side, line = _ANCHORS[i]
            body.update(path=path, side=side, line=line)
        else:
            url += f"/{state['threads'][i]['id']}/{action}"
        if action != "resolve":
            body["body"] = _PRIVATE
        actor = "author" if action == "reply" else "reviewer"
        return ok(self.client.post(url, headers=auth(actor), json=body))

    def review(self, tid, decision):
        url = f"{_TASKS}/{tid}"
        state = ok(self.client.get(url + "/threads", headers=auth("reviewer")))
        body = dict(
            decision=decision,
            comment=_PRIVATE,
            thread_revision=state["revision"],
            patch_sha256=state["patch_sha256"],
        )
        return ok(self.client.post(url + "/review", headers=auth("reviewer"), json=body))

    def new_request(self, prompt):
        req = dict(prompt=prompt, repo_id=self.repos[3])
        receipt = ok(self.client.post("/api/context/preview", headers=auth("author"), json=req))
        return dict(req, mode="remote", confirm_remote=True, context_digest=receipt["digest"])

    def rejected(self):
        body = self.new_request("请调整 stock.remaining 的库存下限，避免负库存。")
        task = ok(self.client.post(_TASKS, headers=auth("author", uid()), json=body), 202)
        answers = iter(
            [
                {"paths": ["stock.py"], "plan": ["核对库存", "调整下限"]},
                {
                    "summary": _PRIVATE,
                    "edits": [
                        {
                            "path": "stock.py",
                            "before": "return stock - held",
                            "after": "return max(0, stock - held)",
                        }
                    ],
                },
            ]
        )

        def reply(request):
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(next(answers))}}]}
            )

        assert work_once(
            replace(self.cfg, key="fixture-only", keys={}),
            self.sessions,
            httpx.MockTransport(reply),
        )
        # Rejection is legal with outstanding discussion. Its unanswered question
        # must not become a second item or a counter on the revise row.
        url = f"{_TASKS}/{task['id']}"
        candidate = ok(self.client.get(url, headers=auth("author")))
        path, side, line = sorted(changed_lines(candidate["diff"]))[0]
        state = ok(self.client.get(url + "/threads", headers=auth("reviewer")))
        payload = dict(
            path=path,
            side=side,
            line=line,
            body=_PRIVATE,
            revision=state["revision"],
            patch_sha256=state["patch_sha256"],
        )
        ok(self.client.post(url + "/threads", headers=auth("reviewer"), json=payload))
        self.check("reviewer")
        assert ids(self.page("author", kind="reply")) == [task["id"]]
        return self.review(task["id"], "reject")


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
def lab(request, tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("network transport reached")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    url = f"sqlite:///{tmp_path}/inbox.db"
    if request.param == "postgres":
        url = os.environ["REPOMIND_TEST_PG"]
        assert url.startswith("postgresql+psycopg://")
    team = "inbox-" + uid()
    foreign = team + "-other"
    cfg = Config(
        database=url,
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid/v1",
        keys={
            _KEYS["author"]: Principal(team, "Alice", "developer"),
            _KEYS["peer"]: Principal(team, "Bob", "developer"),
            _KEYS["reviewer"]: Principal(team, "Ren", "reviewer"),
            _KEYS["other"]: Principal(team, "Kai", "reviewer"),
            _KEYS["self"]: Principal(team, "Alice", "reviewer"),
            _KEYS["foreign"]: Principal(foreign, "Ren", "reviewer"),
        },
    )
    with TestClient(create_app(cfg)) as client:
        with client.app.state.sessions() as db:
            sessions = sessionmaker(db.get_bind(), expire_on_commit=False)

        @event.listens_for(sessions, "do_orm_execute")
        def scope_worker(state):
            if state.is_select:
                state.statement = state.statement.options(
                    with_loader_criteria(Task, Task.workspace == team)
                )

        repos = [uid() for _ in range(4)]
        with sessions.begin() as db:
            for i, rid in enumerate(repos):
                files = _FILES if i == 3 else SAMPLE_FILES
                db.add(
                    Repo(
                        id=rid,
                        workspace=foreign if i == 2 else team,
                        name=f"stock-{i}",
                        sample=i != 3,
                        revision=digest(files),
                        graph=build_index(files),
                        files=files,
                    )
                )
        try:
            yield Lab(client, cfg, sessions, repos)
        finally:
            with sessions.begin() as db:
                jobs = db.scalars(
                    update(Task)
                    .where(Task.workspace == team, Task.status.in_(("queued", "running")))
                    .values(status="failed", lease=None, lease_until=0, error="Fixture teardown")
                    .returning(Task)
                )
                for job in jobs:
                    append(db, job, "failed", "Fixture teardown")


def test_review_reply_resolve_lifecycle_uses_open_order_not_reply_order(lab):
    tid = lab.pending()
    lab.check("reviewer", "review", tid=tid)
    lab.check("author")
    lab.check("self")
    for i in range(3):
        view = lab.change(tid, "open", i)
    first, second, third = [thread["id"] for thread in view["threads"]]
    lab.check("reviewer")
    lab.check("author", "reply", tid=tid, thread=first, replies=3)
    lab.check("peer")
    lab.change(tid, "reply", 1)
    lab.check("other", "resolve", tid=tid, thread=second, replies=2, resolves=1)
    lab.check("author", "reply", tid=tid, thread=first, replies=2, resolves=1)
    lab.check("self")
    lab.change(tid, "reply", 0)
    lab.check("reviewer", "resolve", tid=tid, thread=first, replies=1, resolves=2)
    lab.check("author", "reply", tid=tid, thread=third, replies=1, resolves=2)
    lab.change(tid, "resolve", 0)
    lab.check("reviewer", "resolve", tid=tid, thread=second, replies=1, resolves=1)
    lab.change(tid, "resolve", 1)
    lab.check("reviewer")
    lab.change(tid, "reply", 2)
    lab.check("author")
    lab.change(tid, "resolve", 2)
    lab.check("reviewer", "review", tid=tid)
    # Reopening the same line is a fresh thread, not a reactivation of its old ID.
    reopened = lab.change(tid, "open", 1)["threads"][-1]["id"]
    assert reopened != second
    lab.check("author", "reply", tid=tid, thread=reopened, replies=1)
    lab.change(tid, "reply", 3)
    lab.check("reviewer", "resolve", tid=tid, thread=reopened, resolves=1)
    lab.change(tid, "resolve", 3)
    lab.review(tid, "approve")
    lab.check("reviewer")
    lab.check("author")


def test_revise_only_while_remote_enabled_and_no_revision_child(lab):
    demo = lab.pending()
    lab.review(demo, "reject")
    lab.check("author")
    parent = lab.rejected()
    lab.check("author", "revise", tid=parent["id"])
    filtered = lab.page("author", kind="review")
    assert not filtered["items"] and filtered["counts"] == dict(_COUNTS, revise=1)
    assert ids(lab.page("author", kind="revise", repo_id=lab.repos[3])) == [parent["id"]]
    lab.check("peer")
    lab.check("reviewer")
    assert not lab.page("author", repo_id=lab.repos[0])["items"]
    with TestClient(create_app(replace(lab.cfg, provider="off", model="", base_url=""))) as offline:
        assert ok(offline.get(_INBOX, headers=auth("author")))["counts"] == _COUNTS
    body = lab.new_request("修订 stock.remaining 的下限规则，增加边界处理。")
    body["rejection_digest"] = parent["rejection_digest"]
    child = ok(
        lab.client.post(
            f"{_TASKS}/{parent['id']}/revise", headers=auth("author", uid()), json=body
        ),
        202,
    )
    lab.check("author")
    lab.check("reviewer")
    ok(lab.client.post(f"{_TASKS}/{child['id']}/cancel", headers=auth("author")))
    lab.check("author")


def test_role_workspace_repository_and_category_filters_preserve_facets(lab):
    a = lab.pending()
    b = lab.pending(1, actor="Bob")
    c = lab.pending()
    other = lab.pending(2)
    lab.change(c, "open")
    lab.change(c, "reply")
    assert ids(lab.page("foreign")) == [other]
    assert ids(lab.page("self")) == [b]
    assert ids(lab.page(kind="review")) == sorted([a, b])
    assert ids(lab.page(kind="resolve")) == [c]
    empty = lab.page(kind="reply")
    assert not empty["items"] and empty["counts"] == dict(_COUNTS, review=2, resolve=1)
    scoped = lab.page(kind="resolve", repo_id=lab.repos[0], limit=1)
    assert ids(scoped) == [c] and scoped["counts"] == dict(_COUNTS, review=1, resolve=1)
    assert scoped["next_cursor"] is None
    (row,) = lab.page(repo_id=lab.repos[1])["items"]
    assert row["repo_name"] == "stock-1" and row["requested_by"] == "Bob"
    assert row["created_at"] == _DATE and row["mode"] == "demo"
    assert lab.client.get(_INBOX).status_code == 401
    for rid in (uid(), lab.repos[2]):
        denied = lab.client.get(_INBOX, params={"repo_id": rid}, headers=auth("reviewer"))
        assert denied.status_code == 404 and other not in denied.text


def test_cursor_binding_and_page_size_changes_with_timestamp_ties(lab):
    ordered = sorted(lab.pending() for _ in range(5))
    early = lab.pending(at="2025-01-01T00:00:00.000000+00:00")
    ordered.insert(0, early)
    first = lab.page(limit=1)
    assert ids(first) == ordered[:1] and first["counts"]["review"] == 6
    cursor = first["next_cursor"]
    assert cursor
    for actor, filters in [
        ("reviewer", {"kind": "review"}),
        ("reviewer", {"repo_id": lab.repos[0]}),
        ("other", {}),
        ("foreign", {}),
        ("author", {}),
    ]:
        response = lab.client.get(_INBOX, params={"cursor": cursor, **filters}, headers=auth(actor))
        assert response.status_code == 422
    second = lab.page(cursor=cursor, limit=2)
    last = lab.page(cursor=second["next_cursor"], limit=3)
    assert ids(second) + ids(last) == ordered[1:] and last["next_cursor"] is None
    assert first["counts"] == second["counts"] == last["counts"]
    assert ids(lab.page(limit=50)) == ordered


def test_role_is_bound_even_for_same_actor_and_empty_page_keeps_counts(lab):
    first, last = sorted(lab.pending(actor="Bob") for _ in range(2))
    page = lab.page("self", limit=1)
    cursor = page["next_cursor"]
    assert ids(page) == [first] and cursor
    # Alice has both developer and reviewer credentials in the same workspace.
    assert (
        lab.client.get(_INBOX, params={"cursor": cursor}, headers=auth("author")).status_code == 422
    )
    altered = cursor[:-1] + ("A" if cursor[-1] != "A" else "B")
    assert (
        lab.client.get(_INBOX, params={"cursor": altered}, headers=auth("self")).status_code == 422
    )
    lab.review(last, "approve")
    assert lab.page("self", cursor=cursor) == {
        "items": [],
        "counts": dict(_COUNTS, review=1),
        "next_cursor": None,
    }


def test_invalid_requests(lab):
    for params in [
        {"limit": 0},
        {"limit": 51},
        {"limit": "bad"},
        {"kind": "pending"},
        {"cursor": "not-a-cursor"},
        {"cursor": "*" * 5000},
        {"cursor": ""},
        {"repo_id": ""},
        {"repo_id": "x" * 33},
        {"org": "other"},
        [("kind", "all"), ("kind", "reply")],
        [("limit", "5"), ("limit", "5")],
        [("repo_id", lab.repos[0]), ("repo_id", lab.repos[1])],
    ]:
        assert lab.client.get(_INBOX, params=params, headers=auth("reviewer")).status_code == 422


def test_one_snapshot_per_page_despite_a_concurrent_insert(lab):
    original = sorted(lab.pending() for _ in range(2))
    selected, release = Event(), Event()
    with lab.sessions() as db:
        engine = db.get_bind()

    def pause(conn, cursor, sql, params, ctx, many):
        if (
            not selected.is_set()
            and "tasks" in sql.lower()
            and ctx.compiled
            and ctx.compiled.statement.is_select
        ):
            selected.set()
            assert release.wait(timeout=30)

    event.listen(engine, "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            reading = pool.submit(lab.page, limit=1)
            try:
                assert selected.wait(timeout=20)
                new = lab.pending(at="2027-01-01T00:00:00.000000+00:00")
                earlier = lab.pending(at="2025-01-01T00:00:00.000000+00:00")
            finally:
                release.set()
            first = reading.result(timeout=20)
    finally:
        event.remove(engine, "after_cursor_execute", pause)
    assert ids(first) == original[:1] and first["counts"]["review"] == 2
    second = lab.page(cursor=first["next_cursor"])
    assert ids(second) == [original[1], new] and second["counts"]["review"] == 4
    assert ids(lab.page()) == [earlier, *original, new]
    assert second["next_cursor"] is None


def test_query_count_is_independent_of_page_size(lab):
    for _ in range(12):
        lab.pending()
    with lab.sessions() as db:
        engine = db.get_bind()
    statements = []

    def observe(conn, cursor, sql, params, ctx, many):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append(sql)

    event.listen(engine, "after_cursor_execute", observe)
    try:
        assert len(lab.page()["items"]) == 10
        assert len(statements) == 1
        statement = statements[0].lower()
        for sensitive in (
            "tasks.prompt",
            "tasks.diff",
            "tasks.summary",
            "tasks.refs",
            "tasks.usage",
            "task_review_events.body",
            "repositories.files",
            "repositories.graph",
        ):
            assert sensitive not in statement
        statements.clear()
        assert len(lab.page(repo_id=lab.repos[0], limit=50)["items"]) == 12
        assert 1 <= len(statements) <= 2
    finally:
        event.remove(engine, "after_cursor_execute", observe)
