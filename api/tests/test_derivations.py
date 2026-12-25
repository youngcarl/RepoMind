"""Derive immutable snapshots; never modify the approved proposal or execute code."""

from __future__ import annotations

import io
import json
import zipfile
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import sandbox
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PROMPT
from repomind.snapshots import digest
from repomind.store import Derivation, Repo, ReviewEvent, Task, TaskScope, uid
from repomind.worker import work_once
from sqlalchemy import event

REVIEW = {"X-Demo-Role": "reviewer"}
DECISION = {"decision": "approve", "comment": "检查通过"}
APPROVED_FIELDS = {"patch_sha256", "base_revision"}
EMPTY = dict(derivation=None, repo=None)


def get(c, path, headers=None):
    return c.get(path, headers=headers).raise_for_status().json()


def approve(c, url, headers=REVIEW, **changes):
    task = (
        c.post(url + "/review", json={**DECISION, **changes}, headers=headers)
        .raise_for_status()
        .json()
    )
    return {key: task["review"][key] for key in APPROVED_FIELDS}


@pytest.fixture
def demo(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(cfg)) as c:
        task = get(c, "/api/tasks")[0]
        yield c, "/api/tasks/" + task["id"], task


def test_exact_snapshot_without_executing_code(demo, monkeypatch):
    c, url, task = demo
    before = "/api/repos/" + task["repo_id"]
    assert get(c, url + "/snapshot") == EMPTY
    data = approve(c, url)
    assert data["base_revision"] == digest(SAMPLE_FILES)
    assert data["patch_sha256"] == sha256(task["diff"].encode()).hexdigest()
    old_task = get(c, url)
    old_events = get(c, url + "/events")
    old_bundle = c.get(url + "/handoff").raise_for_status().content
    original = get(c, before)
    monkeypatch.setattr(
        sandbox,
        "_docker_test",
        lambda *_: pytest.fail("snapshot materialization may not execute code"),
    )
    result = c.post(url + "/snapshot", json=data)
    assert result.status_code == 201, result.text
    link = result.json()["derivation"]
    repo = result.json()["repo"]
    after = "/api/repos/" + repo["id"]
    assert repo["id"] != task["repo_id"] and not repo["sample"]
    updated, _ = sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    assert repo["revision"] == digest(updated)
    with zipfile.ZipFile(io.BytesIO(c.get(after + "/archive").raise_for_status().content)) as z:
        assert {path: z.read(path).decode() for path in z.namelist()} == updated
    assert get(c, after) == repo and get(c, before) == original
    assert get(c, url) == old_task and get(c, url + "/events") == old_events
    assert c.get(url + "/handoff").content == old_bundle
    assert len(get(c, "/api/tasks")) == 1
    assert get(c, url + "/snapshot", REVIEW) == result.json()
    assert get(c, before + "/lineage")["children"] == [link]
    assert get(c, after + "/lineage")["ancestors"] == [link]
    assert link["changed_paths"] == ["shop/pricing.py", "tests/test_checkout.py"]
    diff = get(c, "/api/compare?base=" + task["repo_id"] + "&head=" + repo["id"])
    assert diff["counts"]["modified"] == 2
    assert "DISCOUNT_CENTS" in get(c, after + "/source?path=shop%2Fpricing.py")["content"]
    assert "DISCOUNT_CENTS" not in get(c, before + "/source?path=shop%2Fpricing.py")["content"]
    result = get(c, after + "/search?q=test_discount_applies_only_once")
    assert "test_discount_applies_only_once" in result[0]["snippet"]
    assert (
        c.post(
            "/api/tasks",
            json=dict(repo_id=repo["id"], prompt=SAMPLE_PROMPT, mode="demo"),
            headers={"Idempotency-Key": "attempt-replay-on-derived"},
        ).status_code
        == 422
    )
    assert c.post(after + "/example").status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"patch_sha256": "bad"},
        {"base_revision": 1},
        {"base_revision": ""},
        {"workspace": "Other"},
        {"sample": True},
        {"files": {}},
        {"name": "overwritten"},
    ],
)
def test_only_confirmation_not_arbitrary_input(demo, bad):
    c, url, _ = demo
    data = approve(c, url)
    assert c.post(url + "/snapshot", json={**data, **bad}).status_code == 422
    assert len(get(c, "/api/repos")) == 1


@pytest.mark.parametrize(
    "kind",
    [
        "old_review",
        "stale_signed_base",
        "self",
        "decision",
        "missing_checks",
        "check_failed",
        "source",
        "revision",
        "patch",
        "malformed",
        "unsafe",
        "syntax",
        "old_context",
    ],
)
def test_recheck_fails_closed(demo, kind):
    c, url, t = demo
    data = approve(c, url)
    with c.app.state.sessions.begin() as db:
        task = db.get(Task, t["id"])
        repo = db.get(Repo, t["repo_id"])
        if kind == "old_review":
            task.review = {k: v for k, v in task.review.items() if k != "patch_sha256"}
        elif kind == "stale_signed_base":
            task.review = {**task.review, "base_revision": "e" * 64}
        elif kind == "self":
            task.review = {**task.review, "actor": task.requested_by}
        elif kind == "decision":
            task.review = {**task.review, "decision": "reject"}
        elif kind == "missing_checks":
            task.checks = []
        elif kind == "check_failed":
            task.checks = [{"name": "风险扫描", "status": "failed"}]
        elif kind == "source":
            repo.files = {**repo.files, "shop/orders.py": "# different"}
        elif kind == "revision":
            repo.revision = "f" * 64
        elif kind == "patch":
            task.diff = task.diff.replace("20_000", "22_000")
        else:
            if kind == "malformed":
                task.diff = "invalid"
            elif kind == "old_context":
                task.diff = task.diff.replace(
                    "from shop.orders import", "from shop.nonsense import"
                )
            else:
                edits = [
                    dict(
                        path="shop/pricing.py",
                        before=repo.files["shop/pricing.py"][:110],
                        after="import subprocess\n" if kind == "unsafe" else "def broken(:\n",
                    )
                ]
                if kind == "unsafe":
                    edits[0].update(before="return 0", after="import subprocess\n    return 0")
                task.diff = sandbox.validate_edits(repo.files, edits)[1]
            assert task.diff != t["diff"]
            data["patch_sha256"] = sha256(task.diff.encode()).hexdigest()
            task.review = {**task.review, "patch_sha256": data["patch_sha256"]}
    assert c.post(url + "/snapshot", json=data).status_code == 409
    assert get(c, url + "/snapshot") == EMPTY
    assert len(get(c, "/api/repos")) == 1


def test_approval_must_still_match_discussion_history(demo):
    c, url, t = demo
    route = url + "/threads"
    version = {k: get(c, route)[k] for k in ("revision", "patch_sha256")}
    created = (
        c.post(
            route,
            json=dict(**version, path="shop/pricing.py", side="new", line=7, body="threshold?"),
            headers=REVIEW,
        )
        .raise_for_status()
        .json()
    )
    item = route + "/" + created["threads"][0]["id"]
    c.post(item + "/reply", json={**version, "revision": 1, "body": "confirmed"}).raise_for_status()
    c.post(item + "/resolve", json={**version, "revision": 2}, headers=REVIEW).raise_for_status()
    data = approve(c, url, thread_revision=3)
    with c.app.state.sessions.begin() as db:
        db.get(ReviewEvent, (t["id"], 1)).body = "different"
    assert c.post(url + "/snapshot", json=data).status_code == 409


def test_child_drift_never_generates_a_second_copy(demo):
    c, url, _ = demo
    data = approve(c, url)
    first = c.post(url + "/snapshot", json=data).raise_for_status().json()
    with c.app.state.sessions.begin() as db:
        repo = db.get(Repo, first["repo"]["id"])
        repo.files = {"unexpected.py": "changed\n"}
    assert c.post(url + "/snapshot", json=data).status_code == 409
    assert len(get(c, "/api/repos")) == 2


def test_lineage_limits_and_lightweight_single_snapshot_reads(demo):
    c, url, t = demo
    with c.app.state.sessions.begin() as db:
        base = db.get(Repo, t["repo_id"])

        def child(parent):
            repo = Repo(
                id=uid(),
                workspace=base.workspace,
                name="child",
                revision="b" * 64,
                graph={"files": [], "symbols": 0, "edges": []},
                files={"a.py": "original"},
            )
            task = Task(
                id=uid(),
                workspace=base.workspace,
                repo_id=parent.id,
                prompt="no prompt in metadata",
                mode="demo",
                status="approved",
                requested_by="Alex",
                idem=uid(),
            )
            db.add_all([repo, task])
            db.flush()
            db.add(
                Derivation(
                    task_id=task.id,
                    base_id=parent.id,
                    head_id=repo.id,
                    base_revision=parent.revision,
                    head_revision=repo.revision,
                    patch_sha256="a" * 64,
                    created_by="Alex",
                    changed_paths=["a.py"],
                )
            )
            return repo

        last = base
        for _ in range(22):
            last = child(last)
        for _ in range(100):
            child(base)
        high = last.id
    db = c.app.state.sessions.kw["bind"]
    statements = []

    def inspect(conn, cursor, statement, *args):
        statements.append(statement.lower())

    event.listen(db, "before_cursor_execute", inspect)
    try:
        for rid, direction in [(base.id, "children"), (high, "ancestors")]:
            statements.clear()
            rows = get(c, f"/api/repos/{rid}/lineage")
            assert len(rows[direction]) == 20 and rows[direction + "_truncated"]
            assert len(statements) == 3 and any("with recursive" in s for s in statements)
            assert all(
                not any(
                    term in s
                    for term in [
                        "repositories.files",
                        "repositories.graph",
                        "tasks.prompt",
                        "tasks.diff",
                        "tasks.checks",
                        "tasks.review",
                    ]
                )
                for s in statements
            )
            assert "original" not in str(rows)
        assert t["repo_id"] not in {r["id"] for r in get(c, "/api/repos")}
        assert get(c, "/api/repos/" + t["repo_id"])["id"] == t["repo_id"]
    finally:
        event.remove(db, "before_cursor_execute", inspect)


def test_cycle_does_not_lead_to_unbounded_traversal(demo):
    c, url, t = demo
    data = approve(c, url)
    child = c.post(url + "/snapshot", json=data).json()["repo"]
    with c.app.state.sessions.begin() as db:
        task = Task(
            id=uid(),
            workspace="Studio",
            repo_id=child["id"],
            prompt="fixture",
            mode="demo",
            status="approved",
            requested_by="Alex",
            idem=uid(),
        )
        db.add(task)
        db.flush()
        db.add(
            Derivation(
                task_id=task.id,
                base_id=child["id"],
                head_id=t["repo_id"],
                base_revision=child["revision"],
                head_revision=data["base_revision"],
                patch_sha256="a" * 64,
                created_by="Alex",
                changed_paths=["shop/pricing.py"],
            )
        )
    assert c.get("/api/repos/" + child["id"] + "/lineage").status_code == 409


@pytest.mark.parametrize("tamper", [None, "receipt", "narrow", "mode"])
def test_remote_chain_requires_fresh_scope_for_each_generation(tmp_path, tamper):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/chain.db",
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid/v1",
        key="fixture",
        keys={
            "owner": Principal("alpha", "Author", "developer"),
            "rev": Principal("alpha", "Reviewer", "reviewer"),
            "else": Principal("beta", "Author", "developer"),
        },
    )
    reviewer = {"Authorization": "Bearer rev"}
    outsider = {"Authorization": "Bearer else"}
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer owner"}) as c:
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("rules.py", "def fee():\n    return 10\n")
            z.writestr("protected.py", "marker = 'EXCLUDED_FIXTURE_9823'\n")
        repo = (
            c.post("/api/repos", files={"file": ("fixture.zip", f.getvalue())})
            .raise_for_status()
            .json()
        )
        first = repo["id"]
        records = []
        calls = []
        previous = None
        for value in (10, 11):
            query = dict(
                repo_id=repo["id"], prompt="更新费用返回值", excluded_paths=["protected.py"]
            )
            preview = c.post("/api/context/preview", json=query).raise_for_status().json()
            assert preview["digest"] != previous
            payload = {
                **query,
                "mode": "remote",
                "context_digest": preview["digest"],
                "confirm_remote": True,
            }
            headers = {"Idempotency-Key": f"rules-fee-{value}"}
            if previous:
                wrong = {**payload, "context_digest": previous}
                assert c.post("/api/tasks", json=wrong, headers=headers).status_code == 409
            task = c.post("/api/tasks", json=payload, headers=headers).raise_for_status().json()
            previous = preview["digest"]
            messages = iter(
                [
                    {"paths": ["rules.py"], "plan": ["复核费用", "更新规则"]},
                    {
                        "summary": "更新费用",
                        "edits": [
                            {
                                "path": "rules.py",
                                "before": f"return {value}",
                                "after": f"return {value + 1}",
                            }
                        ],
                    },
                ]
            )

            def respond(request):
                assert b"EXCLUDED_FIXTURE_9823" not in request.content
                calls.append(request.url.path)
                return httpx.Response(
                    200, json={"choices": [{"message": {"content": json.dumps(next(messages))}}]}
                )

            assert work_once(cfg, c.app.state.sessions, httpx.MockTransport(respond))
            url = "/api/tasks/" + task["id"]
            data = approve(c, url, reviewer)
            if tamper:
                with c.app.state.sessions.begin() as db:
                    model = db.get(Task, task["id"])
                    if tamper == "receipt":
                        db.delete(db.get(TaskScope, task["id"]))
                    elif tamper == "mode":
                        model.mode = "demo"
                    else:
                        patch = sandbox.validate_edits(
                            db.get(Repo, repo["id"]).files,
                            [dict(path="protected.py", before="marker", after="count")],
                        )[1]
                        model.diff = patch
                        data["patch_sha256"] = sha256(patch.encode()).hexdigest()
                        model.review = {**model.review, "patch_sha256": data["patch_sha256"]}
                assert c.post(url + "/snapshot", json=data).status_code == 409
                assert get(c, url + "/snapshot") == EMPTY
                return
            created = c.post(url + "/snapshot", json=data).raise_for_status().json()
            repo = created["repo"]
            records.insert(0, created["derivation"])
            child = "/api/repos/" + repo["id"]
            assert get(c, child + "/lineage", reviewer)["ancestors"] == records
            assert (
                get(c, child + "/source?path=protected.py")["content"]
                == "marker = 'EXCLUDED_FIXTURE_9823'\n"
            )
            for path in (child, child + "/lineage", url + "/snapshot"):
                assert c.get(path, headers=outsider).status_code == 404
                assert c.get(path, headers={"Authorization": "bad"}).status_code == 401
            assert c.post(url + "/snapshot", json=data, headers=outsider).status_code == 404
        assert len(calls) == 4
        assert len(get(c, "/api/tasks")) == 2
        assert get(c, "/api/repos/" + first + "/source?path=rules.py")["content"].endswith(
            "return 10\n"
        )
        assert get(c, child + "/source?path=rules.py")["content"].endswith("return 12\n")
