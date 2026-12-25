"""The review API is a versioned approval gate, not an advisory UI flag."""

import io
import json
import zipfile
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.store import ReviewEvent, Task, Trace
from sqlalchemy import delete

NOTE = "请说明边界条件。<img src=x onerror=alert(1)> [test](#private)"
ANSWER = "private-author-answer\n已有用例，详见测试文件。"
ANCHOR = dict(path="shop/pricing.py", side="old", line=19)
DECIDE = {"decision": "approve", "comment": "checked"}
KEYS = {
    "writer": Principal("Studio", "Alex", "developer"),
    "reviewer": Principal("Studio", "Morgan", "reviewer"),
    "second": Principal("Studio", "Taylor", "reviewer"),
    "self": Principal("Studio", "Alex", "reviewer"),
    "peer": Principal("Studio", "Sam", "developer"),
    "other": Principal("b", "Alex", "developer"),
    "foreign": Principal("b", "Morgan", "reviewer"),
}


def auth(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def app(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/history.db", demo=False, embedded=False, keys=KEYS)
    with TestClient(create_app(cfg)) as c:
        seed(cfg, c.app.state.sessions)
        task = c.get("/api/tasks", headers=auth("writer")).raise_for_status().json()[0]
        yield c, "/api/tasks/" + task["id"], task


def get(c, url):
    return c.get(url, headers=auth("writer")).raise_for_status().json()


def version(data):
    return {k: data[k] for k in ("revision", "patch_sha256")}


def post(c, url, payload, who="reviewer", status=200):
    response = c.post(url, headers=auth(who), json=payload)
    assert response.status_code == status, response.text
    return response.json()


def start(c, base):
    initial = get(c, base)
    created = post(c, base, dict(**version(initial), **ANCHOR, body=NOTE))
    return created, base + "/" + created["threads"][0]["id"]


def resolved(c, base):
    created, item = start(c, base)
    replied = post(c, item + "/reply", dict(**version(created), body=ANSWER), "writer")
    return post(c, item + "/resolve", version(replied), "second")


def test_open_reply_resolve_approve_export(app):
    c, url, task = app
    base = url + "/threads"
    initial = get(c, base)
    assert initial == dict(
        patch_sha256=sha256(task["diff"].encode()).hexdigest(), revision=0, threads=[]
    )
    opened, item = start(c, base)
    thread = opened["threads"][0]
    assert opened["revision"] == 1 and thread["resolved_at"] is None
    assert thread["messages"][0]["body"] == NOTE
    assert thread["messages"][0]["actor"] == "Morgan"
    post(c, item + "/resolve", version(opened), status=409)
    post(c, url + "/review", dict(**DECIDE, thread_revision=1), status=409)
    post(c, base, dict(**version(opened), **ANCHOR, body="same line"), status=409)
    reply = post(c, item + "/reply", dict(**version(opened), body=ANSWER), "writer")
    assert reply["revision"] == 2 and reply["threads"][0]["messages"][1]["body"] == ANSWER
    post(c, item + "/reply", dict(**version(reply), body="not allowed"), "writer", 409)
    post(c, item + "/resolve", version(opened), status=409)
    post(c, url + "/review", dict(**DECIDE, thread_revision=2), status=409)
    done = post(c, item + "/resolve", version(reply), "second")
    assert done["revision"] == 3 and done["threads"][0]["resolved_by"] == "Taylor"
    post(c, item + "/resolve", version(done), status=409)
    post(c, item + "/reply", dict(**version(done), body="again"), "writer", 409)
    for data in [DECIDE, dict(**DECIDE, thread_revision=2), dict(**DECIDE, thread_revision=4)]:
        post(c, url + "/review", data, status=409)
    approved = post(c, url + "/review", dict(**DECIDE, thread_revision=3))
    assert approved["status"] == "approved" and approved["review"]["thread_revision"] == 3
    assert get(c, base) == done
    post(c, base, dict(**version(done), **ANCHOR, body="again"), status=409)
    events = get(c, url + "/events")
    assert [x["kind"] for x in events[-4:]] == [
        "thread_opened",
        "thread_replied",
        "thread_resolved",
        "approved",
    ]
    assert [x["seq"] for x in events] == list(range(1, len(events) + 1))
    assert NOTE not in str(events) + str(approved) and ANSWER not in str(events) + str(approved)
    assert c.get(url + "/patch", headers=auth("writer")).text == task["diff"]
    data = c.get(url + "/handoff", headers=auth("writer")).raise_for_status().content
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "已解决 1 条行讨论" in z.read("PR.md").decode()
        assert json.loads(z.read("verification.json"))["discussions"] == {
            "revision": 3,
            "resolved": [ANCHOR],
        }
        for f in z.namelist():
            assert all(s.encode() not in z.read(f) for s in (NOTE, ANSWER, thread["id"], "Taylor"))


def test_no_actor_spoofing_or_cross_tenant_access(app):
    c, url, _ = app
    base = url + "/threads"
    data = dict(**version(get(c, base)), **ANCHOR, body=NOTE)
    assert c.get(base).status_code == 401
    assert c.get(base, headers=auth("foreign")).status_code == 404
    for who, expected in [("self", 403), ("writer", 403), ("peer", 403), ("foreign", 404)]:
        post(c, base, data, who, expected)
    post(c, base, dict(**data, actor="injected"), status=422)
    opened, item = start(c, base)
    payload = dict(**version(opened), body=ANSWER)
    for who, expected in [("reviewer", 403), ("peer", 403), ("other", 404)]:
        post(c, item + "/reply", payload, who, expected)
    post(c, base + "/absent/reply", payload, "writer", 404)
    replied = post(c, item + "/reply", payload, "writer")
    for who, expected in [("self", 403), ("writer", 403), ("foreign", 404)]:
        post(c, item + "/resolve", version(replied), who, expected)
    assert get(c, base) == replied


def test_reject_preserves_outstanding_objections(app):
    c, url, _ = app
    base = url + "/threads"
    opened, item = start(c, base)
    decision = post(c, url + "/review", {"decision": "reject", "comment": "缺少边界覆盖"})
    assert decision["status"] == "rejected" and get(c, base) == opened
    post(c, item + "/reply", dict(**version(opened), body=ANSWER), "writer", 409)
    for endpoint in ["/handoff", "/patch"]:
        assert c.get(url + endpoint, headers=auth("writer")).status_code == 409


@pytest.mark.parametrize(
    "fields",
    [
        dict(side="new"),
        dict(line=18),
        dict(line=0),
        dict(line=True),
        dict(line="19"),
        dict(path="Shop/pricing.py"),
        dict(path="shop/../shop/pricing.py"),
        dict(path="shop/pricing.py "),
        dict(path="shop/pricing.py\0"),
        dict(path="none"),
        dict(side="before"),
        dict(body=" \n "),
        dict(body="x\0y"),
        dict(body="x" * 1001),
        dict(revision=False),
        dict(revision=0.0),
        dict(patch_sha256="not-sha"),
        dict(revision=-1),
        dict(revision=151),
        dict(role="reviewer"),
    ],
)
def test_invalid_input_never_mutates(app, fields):
    c, url, _ = app
    base = url + "/threads"
    before = get(c, base)
    post(c, base, {**version(before), **ANCHOR, "body": NOTE, **fields}, status=422)
    assert get(c, base) == before


def test_conflict_is_atomic_and_anchors_are_side_specific(app):
    c, url, _ = app
    base = url + "/threads"
    before = get(c, base)
    data = dict(**version(before), **ANCHOR, body=NOTE)
    post(c, base, {**data, "patch_sha256": "0" * 64}, status=409)
    opened = post(c, base, data)
    post(c, base, data, status=409)
    next_payload = {**data, **version(opened), "side": "new", "line": 22}
    second = post(c, base, next_payload)
    assert len(second["threads"]) == 2 and second["revision"] == 2
    assert [t["side"] for t in second["threads"]] == ["old", "new"]
    assert get(c, base) == second


def test_can_revisit_resolved_line_but_not_overwrite_it(app, monkeypatch):
    c, url, _ = app
    base = url + "/threads"
    done = resolved(c, base)
    data = dict(**version(done), **ANCHOR, body="follow-up")
    monkeypatch.setattr("repomind.discussions.MAX_THREADS", 1)
    post(c, base, data, status=409)
    monkeypatch.undo()
    follow = post(c, base, data)
    assert follow["threads"][0] == done["threads"][0] and len(follow["threads"]) == 2
    post(c, url + "/review", dict(**DECIDE, thread_revision=4), status=409)


@pytest.mark.parametrize("corrupt", ["diff", "body", "gap", "all", "actor", "line", "revision"])
def test_export_rechecks_approved_history(app, corrupt):
    c, url, task = app
    done = resolved(c, url + "/threads")
    post(c, url + "/review", dict(**DECIDE, thread_revision=done["revision"]))
    with c.app.state.sessions.begin() as db:
        t = db.get(Task, task["id"])
        if corrupt == "diff":
            t.diff = t.diff.replace("DISCOUNT_CENTS", "CHANGED")
            assert t.diff != task["diff"]
        elif corrupt == "revision":
            t.review = {**t.review, "thread_revision": 0}
        elif corrupt == "all":
            db.execute(delete(ReviewEvent).where(ReviewEvent.task_id == t.id))
        elif corrupt == "gap":
            db.delete(db.get(ReviewEvent, (t.id, 2)))
        else:
            event = db.get(ReviewEvent, (t.id, 1))
            setattr(event, corrupt, {"actor": "Alex", "body": "other", "line": 18}[corrupt])
    for endpoint in ["/handoff", "/patch"]:
        assert c.get(url + endpoint, headers=auth("writer")).status_code == 409


@pytest.mark.parametrize("missing", ["history", "trace"])
def test_partial_restore_is_not_treated_as_review_without_discussion(app, missing):
    c, url, task = app
    start(c, url + "/threads")
    with c.app.state.sessions.begin() as db:
        if missing == "history":
            db.execute(delete(ReviewEvent).where(ReviewEvent.task_id == task["id"]))
        else:
            db.execute(
                delete(Trace).where(Trace.task_id == task["id"], Trace.kind == "thread_opened")
            )
    post(c, url + "/review", DECIDE, status=409)
    assert get(c, url)["status"] == "pending_review"


def test_approval_without_discussions_still_binds_patch(app):
    c, url, task = app
    expected = sha256(task["diff"].encode()).hexdigest()
    post(c, url + "/review", dict(**DECIDE, patch_sha256="a" * 64), status=409)
    post(c, url + "/review", dict(**DECIDE, patch_sha256="not-valid"), status=422)
    data = post(c, url + "/review", dict(**DECIDE, patch_sha256=expected))
    assert data["review"]["patch_sha256"] == expected
    with c.app.state.sessions.begin() as db:
        current = db.get(Task, task["id"])
        current.diff = current.diff.replace("DISCOUNT_CENTS", "CHANGED")
        assert current.diff != task["diff"]
    for suffix in ["/patch", "/handoff"]:
        assert c.get(url + suffix, headers=auth("writer")).status_code == 409


def test_preexisting_approvals_are_not_backfilled(app):
    c, url, task = app
    post(c, url + "/review", DECIDE)
    with c.app.state.sessions.begin() as db:
        current = db.get(Task, task["id"])
        # Before digest capture, neither base nor protocol version existed either.
        current.review = {
            key: value
            for key, value in current.review.items()
            if key not in {"patch_sha256", "base_revision", "handoff_version"}
        }
    old = c.get(url + "/handoff", headers=auth("writer"))
    assert old.status_code == 200
    with zipfile.ZipFile(io.BytesIO(old.content)) as z:
        info = json.loads(z.read("verification.json"))
        assert info["version"] == 1 and "integrity" not in info
    assert "patch_sha256" not in get(c, url)["review"]


@pytest.mark.parametrize("damage", ["patch_sha256", "base_revision", "actor", "version"])
def test_v2_cannot_downgrade_when_an_approval_binding_is_missing(app, damage):
    c, url, task = app
    post(c, url + "/review", DECIDE)
    with c.app.state.sessions.begin() as db:
        current = db.get(Task, task["id"])
        review = dict(current.review)
        assert review["handoff_version"] == 2
        if damage == "actor":
            review["actor"] = task["requested_by"]
        elif damage == "version":
            review["handoff_version"] = 1
        else:
            del review[damage]
        current.review = review
    for route in ("/patch", "/handoff"):
        assert c.get(url + route, headers=auth("writer")).status_code == 409


def test_patch_drift_before_decision_blocks_approval_and_new_replies(app):
    c, url, task = app
    opened, item = start(c, url + "/threads")
    with c.app.state.sessions.begin() as db:
        db.get(Task, task["id"]).diff = "invalid"
    assert c.get(url + "/threads", headers=auth("writer")).status_code == 409
    post(c, item + "/reply", dict(**version(opened), body=ANSWER), "writer", 409)
    post(c, url + "/review", dict(**DECIDE, thread_revision=1), status=409)
    assert (
        post(c, url + "/review", {"decision": "reject", "comment": "重新生成"})["status"]
        == "rejected"
    )
