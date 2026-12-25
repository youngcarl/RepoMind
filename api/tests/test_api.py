"""End to end API authorization, queue, snapshots and human review gates."""

import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_PROMPT
from repomind.store import LeaseLost, record, take_job
from repomind.worker import work_once

REVIEWER = {"X-Demo-Role": "reviewer"}
IDEM = {"Idempotency-Key": "test-idempotency-key"}


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(Config(database=f"sqlite:///{tmp_path}/v.db", embedded=False))) as c:
        yield c


def body(c):
    return dict(repo_id=c.get("/api/repos").json()[0]["id"], prompt=SAMPLE_PROMPT, mode="demo")


def snapshot():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("sample/compute.py", "def discount(amount):\n    return 0\n")
        z.writestr("sample/.env", "SHOULD_NOT_BE_INDEXED=1")
    return buf.getvalue()


def test_upload_search_download_and_evidence(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/session").json()["role"] == "developer"
    files = {"file": ("sample.zip", snapshot())}
    assert client.post("/api/repos", files=files, headers=REVIEWER).status_code == 403
    assert client.post("/api/repos", files={"file": ("empty.zip", b"x")}).status_code == 422
    resp = client.post("/api/repos", files=files)
    assert resp.status_code == 201, resp.text
    r = resp.json()
    assert len(r["files"]) == 1
    assert client.get("/api/repos").json()[0] == r
    path = r["files"][0]["path"]
    url = "/api/repos/" + r["id"]
    refs = client.get(url + "/search", params=dict(q="discount")).json()
    content = client.get(url + "/source", params=dict(path=path)).json()["content"]
    assert refs[0]["snippet"] in content
    assert client.get(url + "/source", params=dict(path=".env")).status_code == 404
    archive = zipfile.ZipFile(io.BytesIO(client.get(url + "/archive").content))
    assert archive.namelist() == [path]
    assert archive.read(path).decode() == content
    assert client.post("/api/tasks", json=body(client), headers=IDEM).status_code == 422


def test_decision_and_sse_resume(client):
    t = client.get("/api/tasks").json()[0]
    url = "/api/tasks/" + t["id"]
    assert t["status"] == "pending_review"
    assert client.get(url + "/patch").status_code == 409
    data = dict(decision="approve", comment="已核对金额单位与退款条件")
    assert client.post(url + "/review", json=data).status_code == 403
    assert (
        client.post(url + "/review", json=dict(data, comment="  "), headers=REVIEWER).status_code
        == 422
    )
    review = client.post(url + "/review", json=data, headers=REVIEWER)
    assert review.json()["review"]["comment"] == data["comment"]
    assert review.json()["status"] == "approved"
    assert client.post(url + "/review", json=data, headers=REVIEWER).status_code == 409
    assert client.get(url + "/patch").content == t["diff"].encode()
    events = client.get(url + "/events").json()
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["kind"] == "approved"
    stream = client.get(url + "/stream?after=1", headers={"Last-Event-ID": "3"})
    assert [
        json.loads(s[6:]) for s in stream.text.splitlines() if s.startswith("data: ")
    ] == events[3:]


def test_duplicate_enqueue_and_claim(client):
    data = body(client)

    def create(_):
        r = client.post("/api/tasks", json=data, headers=IDEM)
        assert r.status_code == 202
        return r.json()["id"]

    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(create, range(6)))
        assert len(set(ids)) == 1
        assert len(client.get("/api/tasks").json()) == 2
        claims = list(pool.map(lambda _: work_once(Config(), client.app.state.sessions), range(4)))
        assert sum(claims) == 1
    url = "/api/tasks/" + ids[0]
    assert client.get(url).json()["status"] == "pending_review"
    denied = client.post(
        url + "/review", json=dict(decision="reject", comment="退回"), headers=REVIEWER
    )
    assert denied.json()["status"] == "rejected"
    assert client.get(url + "/patch").status_code == 409


def test_fence_stale_lease(client):
    client.post("/api/tasks", json=body(client), headers=IDEM).raise_for_status()
    sessions = client.app.state.sessions
    t, _, old = take_job(sessions, ttl=-1)
    new, _, token = take_job(sessions)
    assert new.id == t.id and token != old
    with pytest.raises(LeaseLost):
        record(sessions, t.id, old, "ready", "stale", status="pending_review")
    record(sessions, t.id, token, "failed", "worker", status="failed")
    assert client.get("/api/tasks/" + t.id).json()["status"] == "failed"


def test_request_guards(client):
    data = body(client)
    assert client.post("/api/tasks", json=data).status_code == 422
    assert (
        client.post(
            "/api/tasks", json=data, headers={**IDEM, "Origin": "https://wrong.invalid"}
        ).status_code
        == 403
    )
    assert client.post("/api/tasks", json=data, headers={**IDEM, **REVIEWER}).status_code == 403
    assert (
        client.post("/api/tasks", json=dict(data, mode="remote"), headers=IDEM).status_code == 409
    )
    assert client.post("/api/tasks", content=b"x" * 20000, headers=IDEM).status_code == 413
    assert (
        client.post("/api/tasks", json=dict(data, prompt="other"), headers=IDEM).status_code == 422
    )


def test_team_mode_access_and_no_implicit_retry(tmp_path):
    keys = {
        "d" * 32: Principal("A", "dev", "developer"),
        "e" * 32: Principal("B", "dev", "developer"),
        "r" * 32: Principal("A", "dev", "reviewer"),
        "s" * 32: Principal("A", "lead", "reviewer"),
    }
    cfg = Config(
        database=f"sqlite:///{tmp_path}/team.db",
        embedded=False,
        demo=False,
        keys=keys,
        provider="openai",
        base_url="https://provider.invalid/v1",
        model="fake",
    )

    def auth(key):
        return {"Authorization": "Bearer " + key * 32, **IDEM}

    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/session", headers=REVIEWER).status_code == 401
        assert (
            c.get("/api/session", headers={**auth("d"), **REVIEWER}).json()["role"] == "developer"
        )
        r = c.post("/api/repos", files={"file": ("test.zip", snapshot())}, headers=auth("d")).json()
        rid = r["id"]
        assert c.get("/api/repos", headers=auth("e")).json() == []
        assert c.get(f"/api/repos/{rid}/archive", headers=auth("e")).status_code == 404
        scope = dict(repo_id=rid, prompt="为 discount 增加优惠", excluded_paths=[])
        preview = (
            c.post("/api/context/preview", json=scope, headers=auth("d")).raise_for_status().json()
        )
        data = dict(**scope, mode="remote", context_digest=preview["digest"], confirm_remote=True)
        t = c.post("/api/tasks", json=data, headers=auth("d")).json()
        assert c.post("/api/tasks", json=data, headers=auth("e")).status_code == 404
        assert (
            c.post(
                "/api/tasks", json=dict(data, prompt="另一项新的需求"), headers=auth("d")
            ).status_code
            == 409
        )
        url = "/api/tasks/" + t["id"]
        assert (
            c.get(
                f"/api/repos/{rid}/impact", params=dict(path="compute.py"), headers=auth("e")
            ).status_code
            == 404
        )
        assert c.get(url + "/impact", headers=auth("d")).status_code == 409
        for suffix in ("", "/events", "/stream", "/patch", "/impact", "/handoff"):
            assert c.get(url + suffix, headers=auth("e")).status_code == 404
        sessions = c.app.state.sessions
        assert take_job(sessions, ttl=-1)
        assert take_job(sessions) is None
        assert c.get(url, headers=auth("d")).json()["status"] == "failed"
        assert c.get("/api/repos", headers=auth("d")).json()[0] == r
        path = r["files"][0]["path"]
        docs = iter(
            [
                dict(paths=[path], plan=["添加规则"]),
                dict(
                    summary="修改折扣",
                    edits=[
                        dict(
                            path=path, before="return 0", after="return 20 if amount >= 200 else 0"
                        )
                    ],
                ),
            ]
        )

        def handler(req):
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(next(docs))}}]}
            )

        t = c.post(
            "/api/tasks", json=data, headers={**auth("d"), "Idempotency-Key": "second-key"}
        ).json()
        assert work_once(cfg, sessions, httpx.MockTransport(handler))
        url = "/api/tasks/" + t["id"]
        assert c.get(url, headers=auth("d")).json()["status"] == "pending_review"
        data = dict(decision="approve", comment="approved")
        assert c.post(url + "/review", json=data, headers=auth("r")).status_code == 403
        assert c.post(url + "/review", json=data, headers=auth("s")).status_code == 200


def test_missing_config_fails_closed(monkeypatch):
    monkeypatch.setenv("REPOMIND_DEMO", "0")
    monkeypatch.delenv("REPOMIND_KEYS", raising=False)
    with pytest.raises(RuntimeError):
        Config.load()
