"""Independently consented revisions, immutable rejection and result-vs-result diffs."""

import io
import json
import zipfile
from dataclasses import dataclass, replace
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import materialize, revisions, sandbox
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.snapshots import digest
from repomind.store import DailyCalls, Repo, Task, TaskRevision, TaskScope
from repomind.worker import work_once
from sqlalchemy import event, update

D, R, OTHER = ("d" * 32, "r" * 32, "z" * 32)
FILES = {
    f"{name}.py": f"def {name}():\n    return {i}\n"
    for i, name in enumerate(("quote", "policy", "billing", "fees", "skip"))
}
FILES["skip.py"] += "# EXCLUDED_9271\n"
ASK = "请调整 quote 和 policy，保留计价记录 café。"
FOLLOW = "重新调整 quote 和 policy 并保留费用上限。"
WHY = "REVIEW_ONLY_e61d"
THREAD = "DISCUSSION_ONLY_f97a"
TASKS = "/api/tasks"
PREVIEW = "/api/context/preview"
COMPARE = "/revision/diff"
PLAN = {
    "plan": ["核对不同计价入口", "对齐返回值"],
    "paths": ["quote.py", "policy.py", "billing.py", "fees.py"],
}
FIRST = {"quote": 20, "policy": 30, "billing": 40}
SECOND = {"quote": 25, "policy": 30, "fees": 50}


def headers(who=D, key=None):
    result = {"Authorization": "Bearer " + who}
    if key:
        result["Idempotency-Key"] = key
    return result


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def edits(values):
    return [
        dict(
            path=f"{name}.py",
            before=FILES[f"{name}.py"].strip().splitlines()[-1],
            after=f"    return {v}",
        )
        for name, v in values.items()
    ]


def upload(c):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for path, text in FILES.items():
            z.writestr(path, text)
    return ok(
        c.post("/api/repos", files={"file": ("fixture.zip", b.getvalue())}, headers=headers()), 201
    )


@dataclass
class Lab:
    c: TestClient
    cfg: Config
    repo: dict
    parent: str = ""
    rejected: dict | None = None

    @property
    def sessions(self):
        return self.c.app.state.sessions

    def get(self, url, who=D):
        return ok(self.c.get(url, headers=headers(who)))

    def body(self, prompt=FOLLOW, **changes):
        opts = dict(
            repo_id=self.repo["id"],
            prompt=prompt,
            excluded_paths=["skip.py"],
            pinned_paths=["policy.py"],
        )
        opts.update(changes)
        view = ok(self.c.post(PREVIEW, json=opts, headers=headers()))
        body = dict(opts, mode="remote", context_digest=view["digest"], confirm_remote=True)
        if self.rejected:
            body["rejection_digest"] = self.rejected["rejection_digest"]
        return body

    def submit(self, body=None, key="revision-0001", code=202):
        return ok(
            self.c.post(
                self.parent + "/revise",
                headers=headers(key=key),
                json=body if body is not None else self.body(),
            ),
            code,
        )

    def run(self, values):
        payloads = []

        def respond(request):
            body = json.loads(request.content)
            payloads.append(json.loads(body["messages"][-1]["content"]))
            answer = (
                PLAN if len(payloads) == 1 else {"summary": "调整返回值", "edits": edits(values)}
            )
            content = json.dumps(answer, ensure_ascii=False)
            return httpx.Response(
                200,
                json={"content": [{"type": "text", "text": content}]}
                if self.cfg.provider == "anthropic"
                else {"choices": [{"message": {"content": content}}]},
            )

        assert work_once(
            replace(self.cfg, keys={}, key="fixture"), self.sessions, httpx.MockTransport(respond)
        )
        assert len(payloads) == 2
        return payloads

    def decide(self, url, decision="reject", who=R):
        return ok(
            self.c.post(
                url + "/review", headers=headers(who), json=dict(decision=decision, comment=WHY)
            )
        )


@pytest.fixture
def lab(tmp_path, monkeypatch, request):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))
    cfg = Config(
        database=f"sqlite:///{tmp_path}/revise.db",
        demo=False,
        embedded=False,
        keys={
            D: Principal("A", "Dev", "developer"),
            R: Principal("A", "Rev", "reviewer"),
            OTHER: Principal("B", "Dev", "developer"),
        },
        provider=getattr(request, "param", "openai"),
        model="synthetic",
        base_url="https://fixture.invalid",
        daily_call_limit=12,
    )
    with TestClient(create_app(cfg)) as c:
        fixture = Lab(c, cfg, upload(c))
        body = fixture.body(ASK)
        task = ok(c.post(TASKS, headers=headers(key="parent-0000"), json=body), 202)
        fixture.parent = TASKS + "/" + task["id"]
        fixture.run(FIRST)
        assert fixture.get(fixture.parent)["status"] == "pending_review"
        yield fixture


@pytest.fixture
def rejected(lab):
    lab.rejected = lab.decide(lab.parent)
    return lab


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
def test_revision_is_independent_of_unresolved_threads_and_private_feedback(lab):
    c, parent = lab.c, lab.parent
    initial = lab.get(parent)
    threads = lab.get(parent + "/threads")
    thread = dict(
        revision=0,
        patch_sha256=threads["patch_sha256"],
        path="quote.py",
        line=2,
        side="new",
        body=THREAD,
    )
    c.post(parent + "/threads", json=thread, headers=headers(R)).raise_for_status()
    rejected = lab.rejected = lab.decide(parent)
    assert rejected["rejection_digest"] and not rejected.get("revision_id")
    history = {s: lab.get(parent + s) for s in ("/threads", "/events", "/evidence", "/context")}
    data = lab.body()
    child = lab.submit(data)
    path = TASKS + "/" + child["id"]
    assert child["revision_of"] == initial["id"] and not child["retry_of"]
    assert not child["review"] and not child["diff"] and not child["usage"]["calls"]
    assert child["context_digest"] != rejected["context_digest"]
    assert lab.get(parent) == dict(rejected, revision_id=child["id"])
    assert c.get(path + "/threads", headers=headers()).status_code == 409
    assert c.get(path + COMPARE, headers=headers()).status_code == 409
    assert c.get(parent + COMPARE, headers=headers()).status_code == 404
    for message in lab.run(SECOND):
        raw = json.dumps(message, ensure_ascii=False)
        assert message["task"] == FOLLOW and all(
            s not in raw
            for s in [
                ASK,
                WHY,
                THREAD,
                "skip.py",
                "EXCLUDED_9271",
                "return 20",
                rejected["rejection_digest"],
                initial["id"],
            ]
        )
    assert lab.get(path + "/context")["excluded_paths"] == ["skip.py"]
    assert lab.get(path + "/context")["pinned_paths"] == ["policy.py"]
    assert lab.get(path + "/threads")["threads"] == []
    trial = lab.get(path + COMPARE, R)
    assert c.get(path + COMPARE, headers=headers(OTHER)).status_code == 404
    assert c.get(path + COMPARE).status_code == 401
    assert c.get(path + COMPARE, headers=headers()).headers["cache-control"] == "no-store"
    assert trial == lab.get(path + COMPARE) and not trial["omitted"]
    assert {p["path"]: p["status"] for p in trial["paths"]} == {
        "quote.py": "modified",
        "policy.py": "retained",
        "billing.py": "dropped",
        "fees.py": "added",
    }
    old, op = sandbox.validate_edits(FILES, edits(FIRST))
    new, np = sandbox.validate_edits(FILES, edits(SECOND))
    assert trial["revision"] == digest(FILES)
    assert trial["prior_sha256"] == sha256(op.encode()).hexdigest()
    assert trial["current_sha256"] == sha256(np.encode()).hexdigest()
    assert trial["diff"] == sandbox._patch(old, new)[1]
    assert materialize.apply_patch(old, trial["diff"]) == new
    assert not any(x in str(trial) for x in ("skip.py", WHY, THREAD, ASK, FOLLOW))
    assert c.get(path + "/patch", headers=headers()).status_code == 409
    approved = lab.decide(path, "approve")
    assert approved["status"] == "approved" and approved["revision_of"] == initial["id"]
    assert lab.submit(data) == approved
    assert lab.get(path + COMPARE) == trial and lab.get(parent) == dict(
        rejected, revision_id=child["id"]
    )
    assert {s: lab.get(parent + s) for s in history} == history
    assert lab.get("/api/quota")["used"] == 4
    assert c.get(parent + "/handoff", headers=headers()).status_code == 409
    with zipfile.ZipFile(
        io.BytesIO(c.get(path + "/handoff", headers=headers()).raise_for_status().content)
    ) as z:
        assert z.read("change.patch").decode() == np
        assert THREAD not in z.read("verification.json").decode()


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("confirm_remote", False, 422),
        ("confirm_remote", 1, 422),
        ("context_digest", None, 422),
        ("context_digest", "0" * 64, 409),
        ("rejection_digest", "a" * 64, 409),
        ("rejection_digest", "A" * 64, 422),
        ("rejection_digest", None, 422),
        ("prompt", "太短", 422),
        ("mode", "demo", 422),
        ("workspace", "B", 422),
        ("comment", "abc", 422),
        ("review", {}, 422),
        ("pinned_paths", [], 409),
        ("excluded_paths", [], 409),
        ("repo_id", "missing", 422),
        ("retry_of", "a" * 32, 422),
        ("diff", "forged", 422),
    ],
)
def test_mismatched_or_unconfirmed_request_never_enqueues(rejected, field, value, code):
    lab = rejected
    data = lab.body()
    data[field] = value
    lab.submit(data, code=code)
    assert lab.get(TASKS) == [lab.rejected]
    assert lab.get("/api/quota")["used"] == 2


@pytest.mark.parametrize(
    "prompt", [ASK, ASK.replace("调整", "调 整"), ASK.replace("é", "e\u0301"), " " + ASK + " "]
)
def test_non_changes_are_not_revisions(rejected, prompt):
    lab = rejected
    lab.submit(lab.body(prompt), code=422)
    assert lab.get(TASKS) == [lab.rejected]


def test_new_snapshot_even_with_identical_digest_is_not_allowed(rejected):
    other = upload(rejected.c)
    assert other["id"] != rejected.repo["id"] and other["revision"] == rejected.repo["revision"]
    rejected.submit(rejected.body(repo_id=other["id"]), code=422)


@pytest.mark.parametrize("decision", ["reject", "approve", None])
def test_review_and_permissions_are_checked_before_admission(lab, decision):
    body = lab.body()
    if decision:
        decided = lab.decide(lab.parent, decision)
        body["rejection_digest"] = decided.get("rejection_digest", "b" * 64)
    else:
        body["rejection_digest"] = "b" * 64
    route = lab.parent + "/revise"
    assert lab.c.post(route, json=body, headers=headers()).status_code == 422
    assert lab.c.post(route, json=body, headers=headers(R, "reviewer-1")).status_code == 403
    assert lab.c.post(route, json=body, headers=headers(OTHER, "other-key")).status_code == 404
    assert lab.c.post(route, json=body, headers=headers(key="main-key")).status_code == (
        202 if decision == "reject" else 409
    )


def test_chain_second_rejection_and_changed_scope(rejected):
    lab = rejected
    old = lab.parent
    one = lab.submit()
    lab.run(FIRST)
    lab.parent = TASKS + "/" + one["id"]
    identical = lab.get(lab.parent + COMPARE)
    assert not identical["diff"] and not identical["omitted"]
    assert all(p["status"] == "retained" for p in identical["paths"])
    lab.rejected = lab.decide(lab.parent)
    two = lab.submit(
        lab.body("请撤销 quote 改动，改为检查费用规则。", pinned_paths=[]), key="new-revision"
    )
    lab.run(SECOND)
    final = lab.get(TASKS + "/" + two["id"])
    assert not final["review"] and final["revision_of"] == one["id"]
    assert lab.get(lab.parent)["revision_id"] == two["id"]
    assert lab.get(lab.parent)["revision_of"] == old.split("/")[-1]
    assert lab.get("/api/quota")["used"] == 6


def test_revision_cancel_then_retry_and_charge_limits(rejected):
    lab = rejected
    data = lab.body()
    with lab.sessions.begin() as db:
        db.execute(update(DailyCalls).values(used=12))
    lab.submit(data, code=429)
    assert lab.get(TASKS) == [lab.rejected]
    with lab.sessions.begin() as db:
        db.execute(update(DailyCalls).values(used=2))
    child = lab.submit(data)
    path = TASKS + "/" + child["id"]
    cancelled = ok(lab.c.post(path + "/cancel", json={}, headers=headers()))
    assert cancelled["revision_of"] == lab.rejected["id"]
    retry = ok(
        lab.c.post(
            path + "/retry", json=dict(confirm_remote=True), headers=headers(key="retry-101")
        ),
        202,
    )
    assert retry["retry_of"] == child["id"] and not retry.get("revision_of")
    lab.submit(data, key="alternate-1", code=409)
    with lab.sessions.begin() as db:
        db.execute(update(DailyCalls).values(used=12))
    assert lab.submit(data)["id"] == child["id"]
    lab.submit(data, key="alternate-2", code=409)


@pytest.mark.parametrize(
    "case",
    [
        "comment",
        "parent_diff",
        "child_diff",
        "base",
        "scope",
        "hash",
        "prompt",
        "actor",
        "workspace",
    ],
)
def test_invalid_links_cannot_export_an_unrelated_diff(rejected, case):
    lab = rejected
    child = lab.submit()
    lab.run(SECOND)
    path = TASKS + "/" + child["id"] + COMPARE
    assert lab.get(path)["diff"]
    with lab.sessions.begin() as db:
        p = db.get(Task, lab.rejected["id"])
        t = db.get(Task, child["id"])
        edge = db.get(TaskRevision, p.id)
        if case == "comment":
            p.review = {**p.review, "comment": "altered"}
        if case == "parent_diff":
            p.diff = t.diff
        if case == "child_diff":
            t.diff = p.diff
        if case == "base":
            db.get(Repo, p.repo_id).revision = "1" * 64
        if case == "scope":
            db.get(TaskScope, t.id).digest = "a" * 64
        if case == "hash":
            edge.rejection_digest = "a" * 64
        if case == "prompt":
            t.prompt = ASK
        if case == "actor":
            t.requested_by = "other"
        if case == "workspace":
            p.workspace = "other"
    r = lab.c.get(path, headers=headers())
    assert r.status_code == (404 if case == "workspace" else 409)
    assert "diff" not in r.json()


def test_eight_file_union_and_size_bound_never_emit_partial_delta():
    base = {f"p{i}.md": "original\n" for i in range(8)}
    previous = {k: ("old\n" if i < 4 else v) for i, (k, v) in enumerate(base.items())}
    current = {k: ("new\n" if i >= 4 else v) for i, (k, v) in enumerate(base.items())}
    result = revisions.changes(base, previous, current)
    assert not result["omitted"] and result["diff"].count("--- a/") == 8
    assert len(result["paths"]) == 8
    for i in range(8):
        path = f"p{i}.md"
        (previous if i < 4 else current)[path] = "a" * 900 + "\n"
        (previous if i < 4 else current)[path] *= 12
    assert len(sandbox._patch(base, previous)[1].encode()) < 65536
    assert len(sandbox._patch(base, current)[1].encode()) < 65536
    omitted = revisions.changes(base, previous, current)
    assert omitted["omitted"] and not omitted["diff"] and len(omitted["paths"]) == 8


def test_bulk_list_uses_single_relationship_query(rejected):
    lab = rejected
    lab.submit()
    statements = []
    with lab.sessions() as db:
        engine = db.get_bind()

    def observe(conn, cursor, sql, params, ctx, many):
        statements.append(sql.lower())

    event.listen(engine, "before_cursor_execute", observe)
    try:
        rows = lab.get(TASKS)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert len(rows) == 2 and len(statements) == 2
    assert "task_revisions" in statements[1] and "repositories.files" not in statements[1]
    assert rows[0]["revision_of"] == rows[1]["id"] and rows[1]["revision_id"] == rows[0]["id"]
