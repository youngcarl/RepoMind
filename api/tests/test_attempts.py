"""Reconcile registered source ranges with actual mock requests, including late replies."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from threading import Event
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import evidence
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import EvidenceReceipt, Repo, RouteBinding, Task, TaskPins, TaskScope, Trace
from repomind.worker import work_once
from sqlalchemy import delete, event, select

AUTHOR, PEER, REVIEWER, OTHER = (x * 32 for x in "abcz")
TEAM = {
    AUTHOR: Principal("team", "Alex", "developer"),
    PEER: Principal("team", "Ben", "developer"),
    REVIEWER: Principal("team", "Casey", "reviewer"),
    OTHER: Principal("elsewhere", "Alex", "developer"),
}
PIN = "notes.md"
PATH = "stock.py"
EXCLUDE = "records/legacy.py"
FILES = {
    PIN: "原文不可回显✨" * 190 + "\n",
    PATH: "def in_stock(total, used):\n    return total - used\n",
    EXCLUDE: "from stock import in_stock\nprivate_note = 'LOCAL_ONLY_9846'\n",
}
PLAN = dict(paths=[PATH], plan=["核对库存单位"])
STAGES = ["planning", "edit", "repair"]


def auth(token):
    return {"Authorization": "Bearer " + token}


def read(c, path, token=AUTHOR):
    return c.get(path, headers=auth(token)).raise_for_status().json()


@dataclass
class Lab:
    c: TestClient
    cfg: Config
    repo: dict
    tid: str
    digest: str

    @property
    def sessions(self):
        return self.c.app.state.sessions

    @property
    def url(self):
        return f"/api/tasks/{self.tid}"

    @property
    def attempts(self):
        return self.url + "/attempts"

    def cancel(self):
        return self.c.post(
            self.url + "/cancel", headers=auth(AUTHOR), json={"reason": "终止本次操作"}
        ).raise_for_status()

    def execute(self, n, ending):
        wire = []
        entered, release = Event(), Event()
        limit = n if ending == "quota" else None
        cfg = replace(self.cfg, key="fixture-worker", keys={}, daily_call_limit=limit)
        repair = n == 3 or (ending == "quota" and n == 2)

        def handle(request):
            assert request.url.host == "fixture.invalid"
            wire.append(json.loads(json.loads(request.content)["messages"][-1]["content"]))
            turn = len(wire)
            assert turn <= n
            if turn == n and ending == "cancel":
                entered.set()
                assert release.wait(20)
            terminal = turn == n and ending in {"cancel", "failed"}
            bad = (turn == 2 and repair) or ending == "invalid"
            after = "return (" if bad else "return max(0, total - used)"
            answer = (
                PLAN
                if turn == 1
                else dict(
                    summary="限制最小库存",
                    edits=[dict(path=PATH, before="return total - used", after=after)],
                )
            )
            text = json.dumps(answer, ensure_ascii=False)
            if cfg.provider == "anthropic":
                reply = dict(
                    stop_reason="refusal" if terminal else "end_turn",
                    content=[dict(type="text", text=text)],
                    usage=dict(input_tokens=9, output_tokens=1),
                )
            else:
                reply = dict(
                    choices=[
                        dict(
                            finish_reason="length" if terminal else "stop",
                            message=dict(content=text),
                        )
                    ],
                    usage=dict(prompt_tokens=9, completion_tokens=1),
                )
            return httpx.Response(200, json=reply)

        transport = httpx.MockTransport(handle)
        if ending == "cancel":
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(work_once, cfg, self.sessions, transport)
                try:
                    assert entered.wait(15)
                    assert read(self.c, self.url)["status"] == "running"
                    assert self.c.get(self.attempts, headers=auth(REVIEWER)).status_code == 409
                    self.cancel()
                    frozen = self.snapshot()
                finally:
                    release.set()
                assert future.result(timeout=20)
            assert self.snapshot() == frozen
        else:
            assert work_once(cfg, self.sessions, transport)
        assert len(wire) == n and EXCLUDE not in str(wire) and "LOCAL_ONLY_9846" not in str(wire)
        assert read(self.c, "/api/quota")["used"] == n
        return wire

    def snapshot(self):
        return tuple(read(self.c, path) for path in (self.url, self.url + "/events", self.attempts))

    def verify(self, wire, status="recorded", scoped=True):
        task, events, result = self.snapshot()
        seq = [item["seq"] for item in events if item["kind"] == "model"]
        assert len(seq) == task["usage"]["calls"] == len(wire)
        attempts = []
        if status == "recorded":
            for i, (payload, number) in enumerate(zip(wire, seq, strict=True)):
                if i:
                    parts = list(payload["sources"].items())
                else:
                    parts = [(r["path"], r["snippet"]) for r in payload["evidence"]]
                spans = [location(path, text) for path, text in parts]
                assert any(s["pinned"] for s in spans)
                attempts.append(dict(seq=number, stage=STAGES[i], spans=spans))
        assert result == dict(
            task_id=self.tid,
            repo_id=self.repo["id"],
            revision=self.repo["revision"],
            context_digest=self.digest if scoped else None,
            status=status,
            attempts=attempts,
        )
        assert all(
            s not in str(result)
            for s in (
                "原文不可回显",
                "total - used",
                "核对库存单位",
                "LOCAL_ONLY_9846",
                EXCLUDE,
                "fixture.invalid",
                "fixture-worker",
                AUTHOR,
                "return (",
            )
        )
        return result


def location(path, text):
    """Compute one-based, inclusive line and column independently from the wire sample."""
    assert text and FILES[path].count(text) == 1
    start = FILES[path].index(text)

    def pos(offset):
        for row, part in enumerate(FILES[path].splitlines(keepends=True), 1):
            if offset < len(part):
                return row, offset + 1
            offset -= len(part)
        pytest.fail("window outside original source")

    left, col = pos(start)
    right, endcol = pos(start + len(text) - 1)
    return dict(
        path=path,
        start=left,
        end=right,
        start_column=col,
        end_column=endcol,
        characters=len(text),
        sha256=sha256(text.encode()).hexdigest(),
        pinned=path == PIN,
    )


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


@pytest.fixture
def lab(tmp_path, request):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/attempts.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider=getattr(request, "param", "openai"),
        base_url="https://fixture.invalid",
        model="fixture",
    )
    with TestClient(create_app(cfg)) as c:
        stream = BytesIO()
        with ZipFile(stream, "w") as z:
            for name, source in FILES.items():
                z.writestr(name, source)
        repo = (
            c.post(
                "/api/repos", files={"file": ("demo.zip", stream.getvalue())}, headers=auth(AUTHOR)
            )
            .raise_for_status()
            .json()
        )
        query = dict(
            repo_id=repo["id"],
            prompt="修改 stock.py 的 in_stock，避免负值。",
            excluded_paths=[EXCLUDE],
            pinned_paths=[PIN],
        )
        preview = (
            c.post("/api/context/preview", json=query, headers=auth(AUTHOR))
            .raise_for_status()
            .json()
        )
        task = (
            c.post(
                "/api/tasks",
                json=dict(
                    query, mode="remote", confirm_remote=True, context_digest=preview["digest"]
                ),
                headers={**auth(AUTHOR), "Idempotency-Key": "attempts-workflow"},
            )
            .raise_for_status()
            .json()
        )
        yield Lab(c, cfg, repo, task["id"], preview["digest"])


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("ending", ["failed", "cancel"])
@pytest.mark.parametrize("n", [1, 2, 3], ids=STAGES)
def test_in_flight_revocation_or_terminal_response_without_patch(lab, n, ending):
    wire = lab.execute(n, ending)
    task = read(lab.c, lab.url)
    assert task["status"] == ("cancelled" if ending == "cancel" else "failed")
    assert task["usage"]["reported_calls"] == n - int(ending == "cancel")
    assert (
        not task["diff"]
        and lab.c.get(lab.url + "/evidence", headers=auth(AUTHOR)).status_code == 409
    )
    lab.verify(wire)


@pytest.mark.parametrize("quota", [0, 1, 2])
def test_quota_counts_registered_requests_not_tentative_turn(lab, quota):
    wire = lab.execute(quota, "quota")
    task = read(lab.c, lab.url)
    assert task["status"] == "failed" and task["diagnosis"]["code"] == "workspace_quota"
    assert not task["diff"]
    lab.verify(wire, "recorded" if quota else "none")


def test_no_record_for_queued_cancellation_and_demo_not_remote(lab, tmp_path):
    assert lab.c.get(lab.attempts, headers=auth(AUTHOR)).status_code == 409
    lab.cancel()
    lab.verify([], "none")
    with TestClient(
        create_app(Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False))
    ) as c:
        tid = c.get("/api/tasks").raise_for_status().json()[0]["id"]
        assert c.get(f"/api/tasks/{tid}/attempts").status_code == 409


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_pending_review_and_final_decision_same_read_only_receipt(lab, decision):
    wire = lab.execute(3, "ready")
    assert read(lab.c, lab.url)["status"] == "pending_review"
    expected = lab.verify(wire)
    assert lab.c.get(lab.attempts).status_code == 401
    assert lab.c.get(lab.attempts, headers=auth(OTHER)).status_code == 404
    with lab.sessions() as db:
        engine = db.get_bind()
    operations = []

    def observe(conn, cursor, sql, params, context, many):
        operations.append(sql.lstrip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", observe)
    try:
        for role in (REVIEWER, PEER):
            response = lab.c.get(lab.attempts, headers=auth(role)).raise_for_status()
            assert response.json() == expected and response.headers["cache-control"] == "no-store"
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert set(operations) == {"SELECT"}
    lab.c.post(
        lab.url + "/review",
        headers=auth(REVIEWER),
        json=dict(decision=decision, comment="已核对变更"),
    ).raise_for_status()
    assert lab.verify(wire) == expected


def test_failed_validation_after_repair_still_has_a_bound_patch(lab):
    wire = lab.execute(3, "invalid")
    task = read(lab.c, lab.url)
    assert task["status"] == "failed" and task["diff"]
    lab.verify(wire)


@pytest.mark.parametrize("scoped", [True, False])
def test_legacy_receipt_absence_not_backfilled_from_current_prompt(lab, scoped):
    wire = lab.execute(2, "failed")
    with lab.sessions.begin() as db:
        db.delete(db.get(EvidenceReceipt, lab.tid))
        if not scoped:
            for table in (TaskScope, TaskPins, RouteBinding):
                db.delete(db.get(table, lab.tid))
    lab.verify(wire, "unavailable", scoped)
    with lab.sessions() as db:
        assert db.get(EvidenceReceipt, lab.tid) is None


@pytest.mark.parametrize(
    "damage",
    [
        "seal",
        "usage",
        "scope",
        "route",
        "pins",
        "baseline",
        "model_trace",
        "plan",
        "extra_patch",
        "missing_patch",
        "changed_patch",
        "seq",
        "stage",
        "drop",
        "span",
        "pin_type",
    ],
)
def test_inconsistent_receipt_or_event_sequence_fails_closed(lab, damage):
    ending = "ready" if damage in ("missing_patch", "changed_patch") else "failed"
    lab.execute(3, ending)
    with lab.sessions.begin() as db:
        row = db.get(EvidenceReceipt, lab.tid)
        task = db.get(Task, lab.tid)
        if damage == "seal":
            row.seal = "1" * 64
        elif damage == "usage":
            task.usage = dict(task.usage, calls=2)
        elif damage == "route":
            db.delete(db.get(RouteBinding, lab.tid))
        elif damage == "pins":
            db.delete(db.get(TaskPins, lab.tid))
        elif damage == "scope":
            db.get(TaskScope, lab.tid).digest = "f" * 64
        elif damage == "baseline":
            repo = db.get(Repo, task.repo_id)
            repo.files = {**repo.files, EXCLUDE: "corrupt = True\n"}
        elif damage == "model_trace":
            db.execute(delete(Trace).where(Trace.task_id == lab.tid, Trace.kind == "model"))
        elif damage == "plan":
            db.scalar(select(Trace).where(Trace.task_id == lab.tid, Trace.kind == "plan")).paths = [
                EXCLUDE
            ]
        elif damage == "changed_patch":
            task.diff = task.diff.replace("max(0", "max(1")
        else:
            frames = json.loads(json.dumps(row.frames))
            if damage == "seq":
                frames[-1]["seq"] += 1
            elif damage == "stage":
                frames[-1]["stage"] = "edit"
            elif damage == "drop":
                frames.pop()
            elif damage == "span":
                frames[-1]["windows"][0]["path"] = EXCLUDE
            elif damage == "pin_type":
                frames[0]["retrieval"][0]["pinned"] = 1
            elif damage == "extra_patch":
                row.patch_sha256 = "0" * 64
            elif damage == "missing_patch":
                row.patch_sha256 = None
            row.frames = frames
            row.seal = evidence.checksum(task, row)
    result = lab.c.get(lab.attempts, headers=auth(REVIEWER))
    assert result.status_code == 409 and set(result.json()) == {"detail"}
    assert EXCLUDE not in result.text and "corrupt" not in result.text
    assert lab.c.get(lab.attempts, headers=auth(OTHER)).status_code == 404
