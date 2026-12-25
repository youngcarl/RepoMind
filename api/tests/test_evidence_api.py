"""Reconcile persisted scope receipts, synthetic wire payloads and hunk evidence."""

import io
import json
import zipfile
from dataclasses import replace
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import evidence
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import EvidenceReceipt, Repo, RouteBinding, Task, TaskPins, TaskScope, Trace
from repomind.worker import work_once
from sqlalchemy import delete, event, select

AUTHOR, PEER, REVIEW, OTHER = (letter * 32 for letter in "aprz")
TEAM = {
    AUTHOR: Principal("Alpha", "Alex", "developer"),
    PEER: Principal("Alpha", "Ben", "developer"),
    REVIEW: Principal("Alpha", "Casey", "reviewer"),
    OTHER: Principal("Beta", "Alex", "developer"),
}
PINS = ["policy/one.md", "policy/two.md"]
PLAN = {"paths": ["inventory.py", "displaced.py"], "plan": ["保留当前库存对账", "处理负值"]}
CODE = "def remaining(total, held):\n    return total - held\n"
TEXT = "".join(f"说明 {n:04d} 🧪 这里的原文不应出现在摘要响应中。\n" for n in range(520))
HIDDEN = "archive/ignored.py"
FILES = {
    PINS[0]: TEXT,
    PINS[1]: "第一行有多字节字符和 emoji。\n" + TEXT,
    "inventory.py": CODE + "".join(f"# comment {i:03d}\n" for i in range(420)),
    "displaced.py": "displaced = 125\n",
    HIDDEN: "note = 'OMITTED_FIXTURE_01234'\n",
}
CHANGE = dict(path="inventory.py", before="total - held", after="max(0, total - held)")
GOOD = dict(summary="超额预留时剩余为零", edits=[CHANGE])
BAD = dict(summary="无效原文", edits=[dict(CHANGE, before="absent anchor")])
TASKS = "/api/tasks"


def headers(actor=AUTHOR, key=None):
    h = {"Authorization": "Bearer " + actor}
    if key:
        h["Idempotency-Key"] = key
    return h


def sha(text):
    return sha256(text.encode()).hexdigest()


def verify_span(raw, span, pinned):
    assert set(span) == {
        "path",
        "start",
        "end",
        "start_column",
        "end_column",
        "pinned",
        "sha256",
        "characters",
    }
    assert span["characters"] == len(raw) and span["sha256"] == sha(raw)
    assert span["pinned"] == pinned
    original = FILES[span["path"]].splitlines(keepends=True)
    start = sum(map(len, original[: span["start"] - 1])) + span["start_column"] - 1
    end = sum(map(len, original[: span["end"] - 1])) + span["end_column"]
    assert FILES[span["path"]][start:end] == raw


def fetch(c, path, actor=AUTHOR):
    return c.get(path, headers=headers(actor)).raise_for_status().json()


@pytest.fixture
def lab(tmp_path, monkeypatch, request):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))
    cfg = Config(
        database=f"sqlite:///{tmp_path}/case.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider=getattr(request, "param", "openai"),
        model="synthetic",
        base_url="https://fixture.invalid",
    )
    with TestClient(create_app(cfg)) as c:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            for name, body in FILES.items():
                z.writestr(name, body)
        repo = (
            c.post("/api/repos", files={"file": ("test.zip", buffer.getvalue())}, headers=headers())
            .raise_for_status()
            .json()
        )
        query = dict(
            repo_id=repo["id"],
            prompt="修复 inventory.remaining 中 total 和 held 的差值。",
            pinned_paths=PINS,
            excluded_paths=[HIDDEN],
        )
        preview = (
            c.post("/api/context/preview", json=query, headers=headers()).raise_for_status().json()
        )
        body = dict(query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
        task = c.post(TASKS, json=body, headers=headers(key="evidence-1")).raise_for_status().json()
        yield c, cfg, repo, task["id"]


def drive(lab, answers):
    c, cfg, _, tid = lab
    sessions = c.app.state.sessions
    wire = []
    snapshots = []

    def respond(req):
        turn = len(wire)
        raw = json.loads(json.loads(req.content)["messages"][-1]["content"])
        wire.append(raw)
        # Inspect the committed state through another connection, before replying.
        with sessions() as db:
            row = db.get(EvidenceReceipt, tid)
            snapshots.append((row.frames, row.patch_sha256, row.seal))
        value = answers[turn]
        if isinstance(value, int):
            return httpx.Response(value)
        content = json.dumps(value, ensure_ascii=False)
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": content}]}
            if cfg.provider == "anthropic"
            else {"choices": [{"message": {"content": content}}]},
        )

    assert work_once(
        replace(cfg, keys={}, key="fixture-worker"), sessions, httpx.MockTransport(respond)
    )
    assert len(wire) == len(answers)
    for i, (frames, bound, seal) in enumerate(snapshots, 1):
        assert len(frames) == i and bound is None and len(seal) == 64
        assert frames[-1]["stage"] == ("planning", "edit", "repair")[i - 1]
        assert "OMITTED_FIXTURE" not in str(frames) and HIDDEN not in str(frames)
        assert "total - held" not in str(frames) and "这里的原文" not in str(frames)
    return wire, snapshots


@pytest.mark.parametrize("lab", ["anthropic", "openai"], indirect=True)
@pytest.mark.parametrize("repair", [False, True])
def test_wire_parity_and_positional_coverage(lab, repair):
    c, _, repo, tid = lab
    url = f"{TASKS}/{tid}"
    path = url + "/evidence"
    assert c.get(path, headers=headers()).status_code == 409
    wire, rows = drive(lab, [PLAN, BAD, GOOD] if repair else [PLAN, GOOD])
    assert c.get(path).status_code == 401
    assert c.get(path, headers=headers(OTHER)).status_code == 404
    task = fetch(c, url)
    assert task["status"] == "pending_review"
    r = c.get(path, headers=headers()).raise_for_status()
    assert r.headers["cache-control"] == "no-store"
    report = r.json()
    assert report == fetch(c, path, PEER) == fetch(c, path, REVIEW)
    assert set(report) == {
        "task_id",
        "revision",
        "patch_sha256",
        "mode",
        "status",
        "attempts",
        "hunks",
        "windows",
        "retrieval",
        "reason",
    }
    assert report["status"] == "recorded" and report["mode"] == "remote"
    assert report["revision"] == repo["revision"] and report["patch_sha256"] == sha(task["diff"])
    assert report["attempts"] == 1 + int(repair)
    assert [m["characters"] for m in report["windows"]] == [11000, 11000, 4000]
    assert [m["path"] for m in report["windows"]] == [*PINS, "inventory.py"]
    assert len(report["retrieval"]) == len(wire[0]["evidence"])
    for ref, meta in zip(wire[0]["evidence"], report["retrieval"], strict=True):
        assert meta["path"] == ref["path"]
        verify_span(ref["snippet"], meta, ref["path"] in PINS)
    for i, payload in enumerate(wire[1:], 1):
        assert rows[i][0][-1]["windows"] == report["windows"]
        assert "displaced.py" not in payload["sources"]
        for meta in report["windows"]:
            verify_span(payload["sources"][meta["path"]], meta, meta["path"] in PINS)
    assert report["hunks"][0]["edit_coverage"] == "full"
    assert report["hunks"][0]["removed"] == report["hunks"][0]["added"] == 1
    assert all(
        s not in r.text
        for s in (
            HIDDEN,
            AUTHOR,
            "fixture.invalid",
            "fixture-worker",
            "这里的原文",
            "total - held",
            "OMITTED_FIXTURE",
            "absent anchor",
        )
    )
    assert fetch(c, "/api/quota")["used"] == len(wire)
    c.post(
        url + "/review",
        json={"decision": "approve", "comment": "检查通过"},
        headers=headers(REVIEW),
    ).raise_for_status()
    assert fetch(c, path) == report
    assert fetch(c, "/api/quota")["used"] == len(wire)


@pytest.fixture
def ready(lab):
    drive(lab, [PLAN, GOOD])
    return lab


@pytest.mark.parametrize(
    "damage",
    [
        "seal",
        "patch",
        "result",
        "refs",
        "plan",
        "repo",
        "model",
        "prompt",
        "scope",
        "route",
        "pins",
        "trace",
        "model_trace",
        "usage",
        "moved_span",
        "invented_file",
        "drop_frame",
        "fake_repair",
        "bad_type",
    ],
)
def test_changed_inputs_or_invented_coverage_fail_closed(ready, damage):
    c, _, repo, tid = ready
    path = f"{TASKS}/{tid}/evidence"
    assert fetch(c, path)["status"] == "recorded"
    with c.app.state.sessions.begin() as db:
        task = db.get(Task, tid)
        row = db.get(EvidenceReceipt, tid)
        if damage == "seal":
            row.seal = "a" * 64
        elif damage == "patch":
            row.patch_sha256 = "0" * 64
        elif damage == "result":
            task.diff = task.diff.replace("max(0", "max(1")
        elif damage == "refs":
            task.refs = []
        elif damage == "plan":
            task.plan = ["new plan"]
        elif damage == "repo":
            base = db.get(Repo, repo["id"])
            base.files = {**base.files, HIDDEN: "tampered = True"}
        elif damage == "model":
            task.model = "other"
        elif damage == "prompt":
            task.prompt = "changed"
        elif damage == "scope":
            db.get(TaskScope, tid).digest = "d" * 64
        elif damage == "route":
            db.get(RouteBinding, tid).route_id = "c" * 64
        elif damage == "pins":
            db.execute(delete(TaskPins).where(TaskPins.task_id == tid))
        elif damage == "trace":
            db.scalar(select(Trace).where(Trace.task_id == tid, Trace.kind == "plan")).paths = [
                HIDDEN
            ]
        elif damage == "model_trace":
            db.execute(delete(Trace).where(Trace.task_id == tid, Trace.kind == "model"))
        elif damage == "usage":
            task.usage = {**task.usage, "calls": 3}
        else:
            # Even recomputing the unkeyed checksum cannot bypass independent reconstruction.
            frames = json.loads(json.dumps(row.frames))
            if damage == "moved_span":
                frames[1]["windows"][0]["start_column"] += 1
            elif damage == "invented_file":
                frames[0]["retrieval"][0]["path"] = HIDDEN
            elif damage == "drop_frame":
                frames.pop()
            elif damage == "fake_repair":
                frames.append(dict(frames[-1], stage="repair"))
            elif damage == "bad_type":
                frames[1]["windows"][0]["pinned"] = 1
            row.frames = frames
            row.seal = evidence.checksum(task, row)
    resp = c.get(path, headers=headers(REVIEW))
    assert resp.status_code == 409 and set(resp.json()) == {"detail"}
    assert HIDDEN not in resp.text and "tampered" not in resp.text


def test_absent_history_is_not_synthesized_or_written_back(ready):
    c, _, _, tid = ready
    with c.app.state.sessions.begin() as db:
        db.execute(delete(EvidenceReceipt).where(EvidenceReceipt.task_id == tid))
    path = f"{TASKS}/{tid}/evidence"
    for _ in range(2):
        result = fetch(c, path)
        assert result["status"] == "unavailable" and result["reason"] and result["attempts"] == 0
        assert not result["windows"] and not result["retrieval"] and not result["hunks"]
    with c.app.state.sessions() as db:
        assert not db.get(EvidenceReceipt, tid)


def test_unsuccessful_repair_still_describes_the_final_candidate(lab):
    c, _, _, tid = lab
    invalid = dict(summary="invalid Python", edits=[dict(CHANGE, after="(")])
    drive(lab, [PLAN, invalid, invalid])
    path = f"{TASKS}/{tid}"
    task = fetch(c, path)
    assert task["status"] == "failed" and task["diff"]
    report = fetch(c, path + "/evidence")
    assert report["patch_sha256"] == sha(task["diff"]) and report["attempts"] == 2
    assert report["status"] == "recorded"


def test_request_failure_has_no_fabricated_patch(lab):
    c, _, _, tid = lab
    drive(lab, [PLAN, 502])
    assert c.get(f"{TASKS}/{tid}/evidence", headers=headers()).status_code == 409
    with c.app.state.sessions() as db:
        row = db.get(EvidenceReceipt, tid)
        assert len(row.frames) == 2 and row.patch_sha256 is None


def test_no_replay_of_an_uncommitted_registration(lab):
    c, _, _, tid = lab
    sessions = c.app.state.sessions
    with sessions() as db:
        engine = db.get_bind()
    interruptions = []

    def interrupt(conn, cursor, sql, params, context, many):
        if context.isinsert and EvidenceReceipt.__tablename__ in sql:
            interruptions.append(sql)
            raise RuntimeError("interrupted")

    event.listen(engine, "after_cursor_execute", interrupt)
    try:
        drive(lab, [])
    finally:
        event.remove(engine, "after_cursor_execute", interrupt)
    assert len(interruptions) == 1
    assert fetch(c, "/api/quota")["used"] == 0
    assert fetch(c, f"{TASKS}/{tid}")["status"] == "failed"
    assert not [t for t in fetch(c, f"{TASKS}/{tid}/events") if t["kind"] == "model"]
    with sessions() as db:
        assert db.get(EvidenceReceipt, tid) is None
