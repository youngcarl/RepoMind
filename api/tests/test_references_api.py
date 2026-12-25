"""Cross-check the historical reference view with real queued synthetic tasks."""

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
from repomind.store import EvidenceReceipt, Task, TaskPins, TaskScope, Trace
from repomind.worker import work_once
from sqlalchemy import delete, event

AUTHOR, PEER, REVIEW, OTHER = (c * 32 for c in "abcz")
TEAM = {
    AUTHOR: Principal("Alpha", "Ari", "developer"),
    PEER: Principal("Alpha", "Bill", "developer"),
    REVIEW: Principal("Alpha", "Chen", "reviewer"),
    OTHER: Principal("Beta", "Ari", "developer"),
}
LEDGER = "core/ledger.py"
PIN = "rules.md"
HIDDEN = "archive/ledger.py"
FILES = {
    LEDGER: (
        "class Ledger:\n"
        "    def balance(self, total, held):\n"
        "        return total - held\n"
        "    def enabled(self):\n"
        "        return True\n"
        + "".join(f"# entry {i}\n" for i in range(12))
        + "def cap_amount(value):\n    return int(value)\n"
    ),
    HIDDEN: "class Ledger:\n    def balance(self):\n        return 'NEVER_DISCLOSE_01234'\n",
    PIN: "不可披露的原文" * 190 + "\n",
    "north/fees.py": "def estimate_fee():\n    return 1\n",
    "south/fees.py": "def estimate_fee():\n    return 2\n",
}
PROMPT = (
    "核对 `ledger.py` 的 `Ledger.balance`、`Ledger.enabled`、`cap_amount` 和 `rules.md`，"
    "参照 `estimate_fee` 与 `fees.py`，避免负值。`missing_charge` 尚未实现。"
)
PLAN = {"paths": [LEDGER], "plan": ["核对边界", "保留非负金额"]}
BAD = dict(summary="无效定位", edits=[dict(path=LEDGER, before="ABSENT_ANCHOR", after="123")])
GOOD = dict(
    summary="负值按零处理",
    edits=[
        dict(path=LEDGER, before="total - held", after="max(0, total - held)"),
        dict(
            path=LEDGER,
            before="    return int(value)",
            after="    value = max(value, 0)\n    return int(value)",
        ),
    ],
)


def headers(actor=AUTHOR):
    return {"Authorization": "Bearer " + actor}


def get(c, path, actor=AUTHOR):
    return c.get(path, headers=headers(actor)).raise_for_status().json()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


@pytest.fixture
def lab(tmp_path, request):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/references.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider=getattr(request, "param", "openai"),
        model="fixture-model",
        base_url="https://fixture.invalid",
    )
    with TestClient(create_app(cfg)) as c:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            for path, body in FILES.items():
                z.writestr(path, body)
        repo = (
            c.post("/api/repos", files={"file": ("case.zip", stream.getvalue())}, headers=headers())
            .raise_for_status()
            .json()
        )
        query = dict(repo_id=repo["id"], prompt=PROMPT, pinned_paths=[PIN], excluded_paths=[HIDDEN])
        preview = (
            c.post("/api/context/preview", json=query, headers=headers()).raise_for_status().json()
        )
        signed = dict(query, context_digest=preview["digest"])
        initial = (
            c.post("/api/context/coverage", json=signed, headers=headers())
            .raise_for_status()
            .json()
        )
        task = (
            c.post(
                "/api/tasks",
                json=dict(signed, mode="remote", confirm_remote=True),
                headers={**headers(), "Idempotency-Key": "fixture-references"},
            )
            .raise_for_status()
            .json()
        )
        yield c, cfg, task["id"], repo["revision"], initial


def run(lab, answers):
    c, cfg, *_ = lab
    wire = []

    def respond(request):
        answer = answers[len(wire)]
        wire.append(json.loads(json.loads(request.content)["messages"][-1]["content"]))
        if isinstance(answer, int):
            return httpx.Response(answer)
        text = json.dumps(answer, ensure_ascii=False)
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": text}]}
            if cfg.provider == "anthropic"
            else {"choices": [{"message": {"content": text}}]},
        )

    assert work_once(
        replace(cfg, keys={}, key="fixture-worker"),
        c.app.state.sessions,
        httpx.MockTransport(respond),
    )
    assert len(wire) == len(answers)
    assert HIDDEN not in str(wire) and "NEVER_DISCLOSE" not in str(wire)
    return wire


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("repair", [False, True])
def test_recorded_stages_match_preview_wire_and_real_changes(lab, repair):
    c, _, tid, revision, initial = lab
    base = f"/api/tasks/{tid}"
    path = base + "/references"
    wire = run(lab, [PLAN, BAD, GOOD] if repair else [PLAN, GOOD])
    assert c.get(path).status_code == 401
    assert c.get(path, headers=headers(OTHER)).status_code == 404
    task = get(c, base)
    assert task["status"] == "pending_review"
    events = get(c, base + "/events")
    seq = [t["seq"] for t in events if t["kind"] == "model"]
    assert len(seq) == len(wire)
    with c.app.state.sessions() as db:
        engine = db.get_bind()
    operations = []

    def watch(conn, cursor, sql, params, ctx, many):
        operations.append(sql.lstrip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", watch)
    try:
        result = c.get(path, headers=headers()).raise_for_status()
        assert result.headers["cache-control"] == "no-store"
        report = result.json()
        assert report == get(c, path, PEER) == get(c, path, REVIEW)
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert set(operations) == {"SELECT"}
    assert get(c, base + "/events") == events
    assert get(c, "/api/quota")["used"] == len(wire)
    assert all(
        s not in result.text
        for s in (
            AUTHOR,
            HIDDEN,
            "NEVER_DISCLOSE",
            "fixture-worker",
            "fixture.invalid",
            "ABSENT_ANCHOR",
            "不可披露",
            "total - held",
            "避免负值",
        )
    )
    stages = ["planning", "edit"] + (["repair"] if repair else [])
    assert report == dict(
        task_id=tid,
        mode="remote",
        revision=revision,
        patch_sha256=sha256(task["diff"].encode()).hexdigest(),
        status="recorded",
        reason=None,
        stages=[dict(stage=stage, seq=n) for stage, n in zip(stages, seq, strict=True)],
        omitted=0,
        items=report["items"],
    )
    items = {r["mention"]: r for r in report["items"]}
    assert items["missing_charge"]["state"] == "missing"
    assert items["ledger.py"]["total"] == items["Ledger.balance"]["total"] == 1
    assert items["estimate_fee"]["total"] == items["fees.py"]["total"] == 2
    assert items[PIN]["candidates"][0]["coverage"] == ["partial"] + ["full"] * (len(wire) - 1)

    # An unchanged definition is visible in hunk 1 as diff context only.
    # Hunk 2 inserts inside cap_amount without deleting a line.
    assert " def enabled(" in task["diff"]
    assert task["diff"].count("@@ -") == 2
    touched = {"ledger.py": [1, 2], "Ledger.balance": [1], "cap_amount": [2]}
    for payload in wire[1:]:
        assert payload["sources"] == {PIN: FILES[PIN], LEDGER: FILES[LEDGER]}
    expected = []
    for before in initial["items"]:
        candidates = []
        for origin in before["candidates"]:
            entry = {k: origin[k] for k in ("path", "symbol", "start", "end", "pinned")}
            coverage = [origin["planning"]] + [
                "full" if entry["path"] in payload["sources"] else "none" for payload in wire[1:]
            ]
            candidates.append(
                dict(**entry, coverage=coverage, hunks=touched.get(before["mention"], []))
            )
        expected.append(dict(before, candidates=candidates))
    assert report["items"] == expected
    c.post(
        base + "/review",
        json={"decision": "approve", "comment": "已确认定位"},
        headers=headers(REVIEW),
    ).raise_for_status()
    assert get(c, path) == report


def test_no_patch_no_reference_inference(lab):
    c, _, tid, *_ = lab
    path = f"/api/tasks/{tid}/references"
    assert c.get(path, headers=headers()).status_code == 409
    run(lab, [PLAN, 502])
    assert c.get(path, headers=headers(REVIEW)).status_code == 409


@pytest.mark.parametrize("damage", ["seal", "scope", "pins", "prompt", "trace", "position"])
def test_corrupt_receipts_cannot_be_reconstructed_from_prompt(lab, damage):
    c, _, tid, *_ = lab
    run(lab, [PLAN, GOOD])
    path = f"/api/tasks/{tid}/references"
    assert get(c, path)["status"] == "recorded"
    with c.app.state.sessions.begin() as db:
        task = db.get(Task, tid)
        row = db.get(EvidenceReceipt, tid)
        if damage == "seal":
            row.seal = "1" * 64
        elif damage == "scope":
            db.get(TaskScope, tid).excluded_paths = []
        elif damage == "pins":
            db.execute(delete(TaskPins).where(TaskPins.task_id == tid))
        elif damage == "prompt":
            task.prompt = "`invented_record`"
        elif damage == "trace":
            db.execute(delete(Trace).where(Trace.task_id == tid, Trace.kind == "model"))
        else:
            frames = json.loads(json.dumps(row.frames))
            frames[0]["retrieval"][0]["path"] = HIDDEN
            row.frames = frames
            row.seal = evidence.checksum(task, row)
    response = c.get(path, headers=headers(REVIEW))
    assert response.status_code == 409 and set(response.json()) == {"detail"}
    assert HIDDEN not in response.text and "invented_record" not in response.text


def test_absent_receipt_is_unavailable_without_backfill(lab):
    c, _, tid, *_ = lab
    run(lab, [PLAN, GOOD])
    path = f"/api/tasks/{tid}/references"
    expected = get(c, path)
    with c.app.state.sessions.begin() as db:
        db.execute(delete(EvidenceReceipt).where(EvidenceReceipt.task_id == tid))
    actual = get(c, path)
    assert actual["reason"]
    assert actual == dict(
        expected, status="unavailable", reason=actual["reason"], stages=[], items=[], omitted=0
    )
    with c.app.state.sessions() as db:
        assert db.get(EvidenceReceipt, tid) is None


def test_demo_replay_splits_one_plan_event_without_fake_model_calls(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/sample.db", embedded=False)
    with TestClient(create_app(cfg)) as c:
        tid = c.get("/api/tasks").raise_for_status().json()[0]["id"]
        base = f"/api/tasks/{tid}"
        events = c.get(base + "/events").raise_for_status().json()
        assert not any(e["kind"] == "model" for e in events)
        seq = next(e["seq"] for e in events if e["kind"] == "plan")
        report = c.get(base + "/references").raise_for_status().json()
        assert report["mode"] == "demo" and report["status"] == "replay"
        assert report["stages"] == [dict(stage=k, seq=seq) for k in ("planning", "edit")]
        assert report["omitted"] == 0 and report["items"] == []
        assert report["patch_sha256"] == c.get(base + "/evidence").json()["patch_sha256"]
