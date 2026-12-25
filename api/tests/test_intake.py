"""Cross-tool patch admission: untrusted producers, reviewable change, no inference."""

import json

import pytest
from pydantic import ValidationError
from repomind import intake

DIFF = (
    "--- a/shop/__init__.py\n+++ b/shop/__init__.py\n@@ -1 +1 @@\n"
    '-"""Orbit Shop checkout domain."""\n+"""Orbit Shop checkout domain, in cents."""\n'
)
BASE = dict(repo_id="demo", revision="c" * 64, producer="cursor", prompt="更新单位", patch=DIFF)


@pytest.mark.parametrize(
    "change",
    [
        {"repo_id": "a/b"},
        {"revision": "x" * 64},
        {"prompt": " "},
        {"prompt": "a\u202eb"},
        {"producer": "unknown"},
        {"producer": True},
        {"patch": "中" * 22000},
        {"patch": ""},
        {"mode": "remote"},
        {"prompt": "a" * 1501},
        {"ticket": "a" * 64},
    ],
)
def test_reject_shape(change):
    with pytest.raises(ValidationError):
        intake.Preview(**{**BASE, **change})


def test_preserve_line_endings_and_space():
    raw = DIFF.replace("\n", " \r\n")
    req = intake.Submit(**dict(BASE, patch=raw, prompt=" check "), ticket="0" * 64)
    assert req.patch == raw and req.prompt == "check"


def sample_preview():
    return dict(
        repo_id="demo",
        revision="c" * 64,
        producer="cursor",
        raw_sha256="a" * 64,
        patch_sha256="b" * 64,
        candidate_revision="d" * 64,
        checks=[],
        submittable=True,
        gate=dict(schema="repomind.gate/v1", verdict="pass", total=0, findings=[]),
    )


def test_ticket_binds_user_scope_request_and_verification():
    from repomind.external_receipt import ticket

    prev = sample_preview()
    options = [
        dict(prev, **{k: v})
        for k, v in [
            ("checks", [{}]),
            ("revision", "f" * 64),
            ("producer", "other"),
            ("raw_sha256", "9" * 64),
            ("repo_id", "d"),
            ("submittable", False),
            ("gate", dict(prev["gate"], omitted=1)),
        ]
    ]
    tickets = {ticket("studio", "alex", "a", p) for p in [prev, *options]}
    tickets.update(
        ticket(*args, prev)
        for args in (("x", "alex", "a"), ("studio", "bob", "a"), ("studio", "alex", "z"))
    )
    assert len(tickets) == len(options) + 4


@pytest.mark.parametrize(
    "change",
    [
        {"producer": "system"},
        {"raw_sha256": "1"},
        {"gate_schema": "x"},
        {"findings": False},
        {"verdict": "block"},
        {"verdict": "review"},
        {"findings": 4},
        {"model": "fake"},
        {"candidate_revision": "c" * 64},
        {"patch_sha256": "c" * 64},
    ],
)
def test_receipt(change):
    from repomind.external_receipt import receipt, valid

    row = receipt(sample_preview())
    assert valid(row, "b" * 64, "d" * 64)
    assert not valid({**row, **change}, "b" * 64, "d" * 64)


REVIEWER = {"X-Demo-Role": "reviewer"}
KEY = {"Idempotency-Key": "external-review-v1"}


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient
    from repomind.api import create_app
    from repomind.config import Config

    with TestClient(
        create_app(Config(database=f"sqlite:///{tmp_path}/intake.db", embedded=False))
    ) as c:
        yield c


def request_for(c):
    repo = c.get("/api/repos").json()[0]
    return dict(BASE, repo_id=repo["id"], revision=repo["revision"])


def test_preview_read_only(client, monkeypatch):
    from repomind import sandbox

    monkeypatch.setattr(sandbox, "_docker_test", lambda *a: pytest.fail("external code executed"))
    initial = client.get("/api/tasks").json()
    data = request_for(client)
    result = client.post("/api/intake/preview", json=data)
    assert result.status_code == 200, result.text
    preview = result.json()
    assert preview["paths"] == ["shop/__init__.py"] and preview["submittable"]
    assert preview["checks"][-1]["status"] == "skipped"
    assert preview["gate"]["executed_tests"] is False
    assert preview["gate"]["patch_sha256"] == preview["patch_sha256"]
    assert preview["candidate_revision"] == preview["gate"]["result_revision"]
    assert preview["ticket"] == client.post("/api/intake/preview", json=data).json()["ticket"]
    assert client.get("/api/tasks").json() == initial
    assert result.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "change,status",
    [
        ({"repo_id": "missing"}, 404),
        ({"revision": "e" * 64}, 409),
        ({"patch": "not-a-diff PRIVATE_CANARY"}, 422),
        ({"patch": "PRIVATE_CANARY" * 6000}, 422),
        ({"producer": "PRIVATE_CANARY"}, 422),
        ({"patch": DIFF.replace("Orbit", "foreign")}, 422),
    ],
)
def test_preview_boundaries(client, change, status):
    resp = client.post("/api/intake/preview", json={**request_for(client), **change})
    assert resp.status_code == status
    assert "PRIVATE_CANARY" not in resp.text


def test_preview_role_and_static_block(client):
    data = request_for(client)
    assert client.post("/api/intake/preview", json=data, headers=REVIEWER).status_code == 403
    data["patch"] = DIFF.rsplit("\n+", 1)[0] + "\n+class :\n"
    r = client.post("/api/intake/preview", json=data)
    assert r.status_code == 200, r.text
    assert r.json()["submittable"] is False and r.json()["ticket"]


def mock_import(client):
    from repomind.store import Task

    data = request_for(client)
    result = client.post("/api/intake/preview", json=data).json()
    with client.app.state.sessions.begin() as db:
        t = Task(
            mode="external",
            workspace="Studio",
            requested_by="Alex",
            repo_id=data["repo_id"],
            prompt=data["prompt"],
            diff=result["diff"],
            checks=result["checks"],
            idem="mock-external",
            status="pending_review",
        )
        db.add(t)
        db.flush()
        db.add(intake.bind(t, result))
        return t.id


APPROVE = {"decision": "approve", "comment": "核对补丁和原始快照后通过"}


def test_approval_is_bound_and_reverified(client, monkeypatch):
    from repomind.handoff_check import verify

    path = "/api/tasks/" + mock_import(client)
    record = client.get(path + "/intake").json()
    assert "ticket" not in record and record["producer"] == "cursor"
    with monkeypatch.context() as m:
        m.setattr(intake.change_gate, "assess", lambda *args, **kw: {"verdict": "block"})
        assert client.post(path + "/review", headers=REVIEWER, json=APPROVE).status_code == 409
    ok = client.post(path + "/review", headers=REVIEWER, json=APPROVE)
    assert ok.status_code == 200, ok.text
    report = verify(client.get(path + "/handoff").content)
    assert report["intake"]["raw_sha256"] == record["raw_sha256"]


@pytest.mark.parametrize(
    "key", ["declaration", "ticket", "gate", "seal", "diff", "prompt", "mode", "missing"]
)
def test_bad_binding(client, key):
    from repomind.store import ImportRecord, Task

    tid = mock_import(client)
    with client.app.state.sessions.begin() as db:
        row = db.get(ImportRecord, tid)
        if key == "missing":
            db.delete(row)
        elif key in ("prompt", "diff", "mode"):
            setattr(db.get(Task, tid), key, "demo")
        else:
            setattr(row, key, "stale")
    path = "/api/tasks/" + tid
    assert client.get(path + "/intake").status_code == 409
    assert client.post(path + "/review", headers=REVIEWER, json=APPROVE).status_code == 409


def ready(client, **changes):
    data = dict(request_for(client), **changes)
    result = client.post("/api/intake/preview", json=data)
    assert result.status_code == 200, result.text
    return dict(data, ticket=result.json()["ticket"])


def submit(client, request=None):
    result = client.post("/api/intake", json=request or ready(client), headers=KEY)
    assert result.status_code == 201, result.text
    return result.json()


def test_submit_once_under_contention_and_after_approval(client):
    from concurrent.futures import ThreadPoolExecutor

    from repomind.store import take_job

    request = ready(client)
    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = list(pool.map(lambda _: submit(client, request), range(5)))
    task = tasks[0]
    assert all(t["id"] == task["id"] for t in tasks)
    assert task["status"] == "pending_review" and task["mode"] == "external"
    assert not task["refs"] and not any(task["usage"].values())
    path = "/api/tasks/" + task["id"]
    assert [e["kind"] for e in client.get(path + "/events").json()] == [
        "imported",
        "verified",
        "ready",
    ]
    assert take_job(client.app.state.sessions) is None
    assert client.get(path + "/handoff").status_code == 409
    assert client.post(path + "/review", json=APPROVE, headers=REVIEWER).status_code == 200
    assert submit(client, request)["status"] == "approved"
    assert len(client.get("/api/tasks").json()) == 2
    assert client.get(path + "/patch").content == DIFF.encode()


def test_reject_ticket_change_and_double_booking(client):
    data = ready(client)
    assert client.post("/api/intake", json=data, headers={**KEY, **REVIEWER}).status_code == 403
    assert client.post("/api/intake", json=data).status_code == 422
    for change in (
        {"producer": "other"},
        {"prompt": "changed"},
        {"patch": DIFF.replace("cents", "USD")},
        {"ticket": "0" * 64},
    ):
        assert client.post("/api/intake", json={**data, **change}, headers=KEY).status_code == 409
    submit(client, data)
    other = ready(client, producer="other")
    assert client.post("/api/intake", json=other, headers=KEY).status_code == 409
    assert len(client.get("/api/tasks").json()) == 2


def test_never_persist_blocked(client):
    broken = ready(client, patch=DIFF.rsplit("\n+", 1)[0] + "\n+def =\n")
    assert client.post("/api/intake", json=broken, headers=KEY).status_code == 409
    assert all(t["mode"] != "external" for t in client.get("/api/tasks").json())


def test_external_to_derived_snapshot_and_evidence_boundary(client):
    task = submit(client)
    url = "/api/tasks/" + task["id"]
    for endpoint in ("/references", "/evidence"):
        data = client.get(url + endpoint).raise_for_status().json()
        assert data["status"] == "unavailable" and data["mode"] == "external"
    record = client.get(url + "/intake").json()
    for endpoint in ("/dependencies", "/test-changes", "/call-impact"):
        data = client.get(url + endpoint).raise_for_status().json()
        assert data["patch_sha256"] == record["patch_sha256"]
    approved = (
        client.post(url + "/review", json=APPROVE, headers=REVIEWER).raise_for_status().json()
    )
    anchors = {k: approved["review"][k] for k in ("base_revision", "patch_sha256")}
    built = client.post(url + "/snapshot", json=anchors)
    assert built.status_code == 201, built.text
    snapshot = built.json()["repo"]
    assert snapshot["revision"] == record["candidate_revision"]
    assert snapshot["id"] != task["repo_id"]
    assert client.post(url + "/snapshot", json=anchors).json() == built.json()


def test_block_proposal_and_snapshot_on_post_approval_tamper(client):
    from repomind.store import ImportRecord

    task = submit(client)
    url = "/api/tasks/" + task["id"]
    approved = client.post(url + "/review", json=APPROVE, headers=REVIEWER).json()
    anchors = {k: approved["review"][k] for k in ("base_revision", "patch_sha256")}
    with client.app.state.sessions.begin() as db:
        db.get(ImportRecord, task["id"]).gate = {"verdict": "pass"}
    for endpoint in ("/dependencies", "/patch", "/handoff", "/references", "/evidence", "/intake"):
        assert client.get(url + endpoint).status_code == 409
    assert client.post(url + "/snapshot", json=anchors).status_code == 409


def test_live_gate_for_internal_and_external_proposals(client):
    demo = client.get("/api/tasks").json()[0]
    task = submit(client)
    for t in (demo, task):
        path = "/api/tasks/" + t["id"]
        before = client.get(path + "/events").json()
        result = client.get(path + "/gate", headers=REVIEWER).raise_for_status().json()
        assert result["schema"] == "repomind.gate/v1" and not result["executed_tests"]
        assert result["patch_sha256"] == intake.external_receipt.fingerprint(t["diff"])
        if t == task:
            assert result == client.get(path + "/intake").json()["gate"]
        assert client.get(path + "/events").json() == before
    assert client.get("/api/tasks/not-real/gate").status_code == 404


def test_cross_workspace_isolation_and_independent_reviewer(tmp_path):
    import io
    import zipfile

    from fastapi.testclient import TestClient
    from repomind.api import create_app
    from repomind.config import Config, Principal

    keys = {
        "dev": Principal("team", "alice", "developer"),
        "owner": Principal("team", "alice", "reviewer"),
        "reviewer": Principal("team", "lee", "reviewer"),
        "other": Principal("aside", "bob", "developer"),
    }
    cfg = Config(database=f"sqlite:///{tmp_path}/team.db", embedded=False, demo=False, keys=keys)

    def auth(actor):
        return {"Authorization": "Bearer " + actor}

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("shop/__init__.py", '"""Orbit Shop checkout domain."""\n')
        z.writestr("README.md", "synthetic team")
    with TestClient(create_app(cfg), headers=auth("dev")) as c:
        repo = (
            c.post("/api/repos", files={"file": ("example.zip", archive.getvalue())})
            .raise_for_status()
            .json()
        )
        data = ready(c)
        assert data["repo_id"] == repo["id"]
        assert c.post("/api/intake", json=data, headers={**auth("other"), **KEY}).status_code == 404
        task = submit(c, data)
        path = "/api/tasks/" + task["id"]
        for route in ("/intake", "/gate", "/references", "/dependencies"):
            assert c.get(path + route, headers=auth("other")).status_code == 404
        assert c.post(path + "/review", json=APPROVE, headers=auth("owner")).status_code == 403
        assert c.post(path + "/review", json=APPROVE, headers=auth("reviewer")).status_code == 200
        assert c.get(path + "/handoff", headers=auth("other")).status_code == 404
        assert c.get(path + "/handoff").status_code == 200


def test_policy_change_preserves_history_but_requires_fresh_review(tmp_path):
    from fastapi.testclient import TestClient
    from repomind.api import create_app
    from repomind.config import Config

    db = f"sqlite:///{tmp_path}/policy.db"
    with TestClient(create_app(Config(database=db, embedded=False))) as c:
        data = ready(c)
        task = submit(c, data)
        path = "/api/tasks/" + task["id"]
        original = c.get(path + "/intake").json()
    policy = '{"schema":"repomind.gate-policy/v1","block_paths":["shop/"]}'
    with TestClient(create_app(Config(database=db, embedded=False, gate_policy_json=policy))) as c:
        assert c.get(path + "/intake").json() == original
        assert c.get(path + "/gate").json()["verdict"] == "block"
        assert c.get(path + "/dependencies").status_code == 200
        assert c.post(path + "/review", json=APPROVE, headers=REVIEWER).status_code == 409
        assert c.post("/api/intake", json=data, headers=KEY).status_code == 409
        blocked = ready(c)
        assert blocked["ticket"] != data["ticket"]
        assert c.post("/api/intake", json=blocked, headers=KEY).status_code == 409
        bad = dict(request_for(c), policy=None)
        assert c.post("/api/intake/preview", json=bad).status_code == 422


def test_policy_invalid_fails_closed(monkeypatch):
    from repomind.config import Config

    monkeypatch.setenv("REPOMIND_DEMO", "1")
    monkeypatch.setenv("REPOMIND_PROVIDER", "off")
    monkeypatch.setenv(
        "REPOMIND_GATE_POLICY", '{"schema":"bad","schema":"repomind.gate-policy/v1"}'
    )
    with pytest.raises(RuntimeError, match="REPOMIND_GATE_POLICY"):
        Config.load()
    assert Config.load(worker=True).gate_policy() is None


def test_pinned_reassessment_on_download(client, tmp_path, capsys):
    from scripts import change_gate

    task = submit(client)
    url = "/api/tasks/" + task["id"]
    review = client.post(url + "/review", json=APPROVE, headers=REVIEWER).json()["review"]
    path = tmp_path / "review.zip"
    path.write_bytes(client.get(url + "/handoff").content)
    argv = ["--handoff", str(path), "--expect-intake"]
    assert change_gate.main(argv + [review["intake_digest"]]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["expectations"] == ["intake"]
    assert result["intake_digest"] == review["intake_digest"]
    assert change_gate.main(argv + ["0" * 64]) == 2
