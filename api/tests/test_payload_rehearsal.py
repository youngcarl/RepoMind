"""Compare trial business JSON budgets with actual LangGraph → adapter boundaries."""

import json
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.provider import Remote
from repomind.worker import work_once
from sqlalchemy import event

PROMPT = '请同步核对 "规则表" `alpha.md`、`beta.md`、`gamma.md` 的边界。'
PATHS = ("alpha.md", "beta.md", "gamma.md")
HIDDEN = "private/rules.md"
MARKER = "ORIGINAL_SOURCE_MARKER"
SHORT = ["核"]
# Each input code point in this legal synthetic plan takes six JSON characters.
LONG = ["\x01" * 300] * 6
AFTER = '"' * 850
DEV = "a" * 32
WORKER = "synthetic-worker-only"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def payload(sources, steps):
    return encode(dict(task=PROMPT, plan=steps, sources=sources))


def fixture_files(minimum):
    """Each replacement adds exactly one JSON escape without moving any window."""
    files = {p: f"# {p}\n{MARKER}\n" + ("中" * 160 + "\n") * 72 for p in PATHS}
    sizes = dict(zip(PATHS, (11000, 11000, 4000), strict=True))

    def sources():
        return {p: files[p][:size] for p, size in sizes.items()}

    if minimum:
        remaining = minimum - len(payload(sources(), SHORT))
        for p, size in sizes.items():
            count = min(files[p][:size].count("中"), remaining)
            files[p] = files[p].replace("中", '"', count)
            remaining -= count
        assert not remaining and len(payload(sources(), SHORT)) == minimum
    files[HIDDEN] = "EXCLUDED_RECORD_MUST_NOT_LEAK\n"
    return files, sources()


def submit(c, minimum, monkeypatch):
    files, sources = fixture_files(minimum)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        for path, text in files.items():
            z.writestr(path, text)
    repo = (
        c.post("/api/repos", files={"file": ("tables.zip", buffer.getvalue())})
        .raise_for_status()
        .json()
    )
    query = dict(
        repo_id=repo["id"], prompt=PROMPT, pinned_paths=list(PATHS[:2]), excluded_paths=[HIDDEN]
    )
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    signed = dict(query, context_digest=preview["digest"])

    with c.app.state.sessions() as db:
        engine = db.get_bind()
    operations = []

    def observe(conn, cursor, sql, params, context, many):
        operations.append(sql.lstrip().split()[0].upper())

    with monkeypatch.context() as dry:
        dry.setattr(Remote, "ask", lambda *_: pytest.fail("rehearsal called provider"))
        event.listen(engine, "before_cursor_execute", observe)
        try:
            response = c.post("/api/context/rehearsal", json=signed).raise_for_status()
            report = response.json()
            assert report == c.post("/api/context/rehearsal", json=signed).raise_for_status().json()
        finally:
            event.remove(engine, "before_cursor_execute", observe)
    assert set(operations) == {"SELECT"}
    assert c.get("/api/tasks").json() == [] and c.get("/api/quota").json()["used"] == 0
    assert response.headers["cache-control"] == "no-store"
    assert report["digest"] == signed["context_digest"] and report["alternative"] is None
    assert all(
        t not in response.text
        for t in (
            MARKER,
            HIDDEN,
            DEV,
            WORKER,
            "fixture.invalid",
            "EXCLUDED_RECORD_MUST_NOT_LEAK",
            "中" * 10,
            "规则表",
            r"\u0001",
        )
    )
    baseline = report["baseline"]
    assert baseline["characters"] == 26000
    assert [(row["path"], row["chosen"]) for row in baseline["rows"]] == [
        (p, len(t)) for p, t in sources.items()
    ]
    budget = baseline["payload"]
    assert set(budget) == {
        "limit",
        "source_json",
        "edit_min",
        "edit_max",
        "repair_extra_max",
        "state",
    }
    assert all(type(v) is int and v > 0 for key, v in budget.items() if key != "state")
    assert budget["limit"] == 48000
    assert budget["source_json"] == len(encode(sources))
    assert budget["edit_min"] == len(payload(sources, SHORT))
    assert budget["edit_max"] == len(payload(sources, LONG))
    # The trial never grants authorization, nor does its estimate replace the receipt.
    headers = {"Idempotency-Key": "rehearsal-wire-test"}
    body = dict(signed, mode="remote")
    assert c.post("/api/tasks", json=body, headers=headers).status_code == 422
    task = (
        c.post("/api/tasks", json=dict(body, confirm_remote=True), headers=headers)
        .raise_for_status()
        .json()
    )
    assert task["context_digest"] == report["digest"]
    return task["id"], sources, budget


@pytest.mark.parametrize("adapter", ["openai", "anthropic"])
@pytest.mark.parametrize(
    "minimum,steps,repair,state,expected,success",
    [
        (None, SHORT, True, "fits", 3, True),
        (None, LONG, False, "fits", 2, True),
        (48000, SHORT, False, "depends", 2, True),
        (48001, SHORT, False, "over", 1, False),
        (40000, LONG, False, "depends", 1, False),
        (47000, SHORT, True, "depends", 2, False),
    ],
    ids=[
        "unicode-repair",
        "six-escaped-steps",
        "exact-limit",
        "one-over",
        "long-plan-over",
        "repair-over",
    ],
)
def test_api_budget_matches_registered_mock_requests(
    tmp_path, monkeypatch, adapter, minimum, steps, repair, state, expected, success
):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))
    cfg = Config(
        database=f"sqlite:///{tmp_path}/wire.db",
        demo=False,
        embedded=False,
        provider=adapter,
        base_url="https://fixture.invalid",
        model="fixture",
        keys={DEV: Principal("studio", "Alex", "developer")},
    )
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + DEV}) as c:
        tid, sources, budget = submit(c, minimum, monkeypatch)
        assert budget["state"] == state
        first = payload(sources, steps)
        assert (len(first) <= 48000) == (expected >= 2)
        if minimum is None:
            assert len(first.encode()) > 48000  # bound counts code points, not bytes
        messages = []

        def respond(request):
            assert request.url.host == "fixture.invalid"
            assert request.url.path == (
                "/v1/messages" if adapter == "anthropic" else "/chat/completions"
            )
            message = json.loads(request.content)["messages"][-1]["content"]
            messages.append(message)
            turn = len(messages)
            if turn == 1:
                answer = dict(plan=steps, paths=list(PATHS))
            else:
                bad = repair and turn == 2
                answer = dict(
                    summary="修订规则表标题",
                    edits=[
                        dict(
                            path=PATHS[0],
                            before="absent_anchor" if bad else "# alpha.md",
                            after=AFTER if bad else "# Alpha",
                        )
                    ],
                )
            text = encode(answer)
            if adapter == "anthropic":
                return httpx.Response(
                    200, json=dict(content=[dict(type="text", text=text)], stop_reason="end_turn")
                )
            return httpx.Response(
                200, json=dict(choices=[dict(message=dict(content=text), finish_reason="stop")])
            )

        worker = replace(cfg, key=WORKER, keys={})
        assert work_once(worker, c.app.state.sessions, httpx.MockTransport(respond))
        url = f"/api/tasks/{tid}"
        task = c.get(url).raise_for_status().json()
        assert (
            len(messages)
            == expected
            == task["usage"]["calls"]
            == c.get("/api/quota").json()["used"]
        )
        assert all(
            len(s) <= 48000 and HIDDEN not in s and "EXCLUDED_RECORD_MUST_NOT_LEAK" not in s
            for s in messages
        )
        assert "sources" not in json.loads(messages[0])
        if expected >= 2:
            assert messages[1] == first
            assert budget["edit_min"] <= len(messages[1]) <= budget["edit_max"]
        if expected == 3:
            correction = json.loads(messages[2])
            assert correction["diagnostic"]
            assert correction["previous_edits"] == [dict(path=PATHS[0], after=AFTER)]
            assert correction["sources"] == sources
            assert 0 < len(messages[2]) - len(messages[1]) <= budget["repair_extra_max"]
        events = c.get(url + "/events").raise_for_status().json()
        assert sum(e["kind"] == "model" for e in events) == expected
        assert sum(e["kind"] == "repair" for e in events) == int(repair)
        attempts = c.get(url + "/attempts").raise_for_status().json()
        assert [r["stage"] for r in attempts["attempts"]] == ["planning", "edit", "repair"][
            :expected
        ]
        if success:
            assert task["status"] == "pending_review" and task["diff"]
        else:
            assert task["status"] == "failed" and not task["diff"]
            assert task["diagnosis"]["code"] == "context_budget"
            assert MARKER not in task["error"]
