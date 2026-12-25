"""Exercise the desktop-only control plane and actual embedded task graph, offline."""

import json
import threading
import time
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app, create_local_app
from repomind.config import Config, Principal

ORIGIN = "http://127.0.0.1:8912"
CONTROL = "/api/local-model"
SECRET = "only-a-synthetic-desktop-credential"
ESCAPED = "synthetic\\escaped-key"
OTHER = "synthetic-replacement-key"
MODEL = "fixture-chat-01"
HEADERS = {"Origin": ORIGIN, "X-RepoMind-Local": "1"}
LOOPBACK = ("127.0.0.1", 53001)


def _client(app, peer=LOOPBACK):
    return TestClient(app, base_url=ORIGIN, client=peer, headers=HEADERS)


@pytest.fixture
def desk(tmp_path, monkeypatch, caplog):
    cfg = Config(database=f"sqlite:///{tmp_path}/desktop.db")
    monkeypatch.setattr(Config, "load", lambda: cfg)

    def offline(*_):
        raise AssertionError("unexpected outbound connection")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    with _client(create_local_app()) as c:
        yield c
    for key in (SECRET, OTHER, ESCAPED):
        assert key not in caplog.text
        for path in tmp_path.glob("desktop.db*"):
            assert key.encode() not in path.read_bytes()


def _settings(c):
    response = c.get(CONTROL).raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    assert SECRET not in response.text and OTHER not in response.text
    return response.json()


def _post(c, action, **body):
    if "revision" not in body:
        body["revision"] = _settings(c)["revision"]
    response = c.post(CONTROL + "/" + action, json=body)
    assert SECRET not in response.text and OTHER not in response.text
    return response


def _enable(c, provider="openai", key=SECRET):
    return _post(c, "enable", provider=provider, model=MODEL, api_key=key).raise_for_status().json()


def _reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


@pytest.mark.parametrize("team", [False, True])
def test_settings_not_installed_by_normal_factory(tmp_path, team):
    token = "fixture-team-token"
    cfg = Config(
        database=f"sqlite:///{tmp_path}/regular.db",
        demo=not team,
        keys={token: Principal("test", "Alice", "developer")} if team else {},
    )
    with _client(create_app(cfg)) as c:
        c.headers["Authorization"] = f"Bearer {token}"
        assert "local_models" not in c.get("/api/session").json()
        assert c.get(CONTROL).status_code == 404
        assert c.post(CONTROL + "/enable", json={}).status_code in (404, 405)
    if team:
        with pytest.raises(ValueError):
            create_app(cfg, desktop=True)


def test_loopback_peer_and_host_are_mandatory(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/other.db")
    with _client(create_app(cfg, desktop=True), peer=("192.0.2.1", 4050)) as c:
        for url in ("/api/session", CONTROL, "/api/health"):
            assert c.get(url).status_code == 403
        assert c.post(CONTROL + "/test", json={}).status_code == 403


def test_browser_boundary_and_input_redaction(desk):
    c = desk
    assert c.get("/docs").status_code == 404
    assert "local_models" not in c.get("/api/session", headers={"X-Demo-Role": "reviewer"}).json()
    assert c.get(CONTROL, headers={"X-Demo-Role": "reviewer"}).status_code == 403
    for headers in (
        {"Origin": "https://127.0.0.1:8912"},
        {"Origin": "null"},
        {"Origin": "http://untrusted.invalid:8912"},
        {"Origin": "http://127.0.0.1:8900"},
        {"Host": "evil.invalid", "Origin": "http://evil.invalid"},
        {"Sec-Fetch-Site": "same-site"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Demo-Role": "reviewer"},
        {"X-RepoMind-Local": ""},
        {"Content-Type": "text/plain"},
    ):
        r = c.post(CONTROL + "/models", json={"api_key": SECRET}, headers=headers)
        assert r.status_code == 403 and SECRET not in r.text
    del c.headers["Origin"]
    assert c.post(CONTROL + "/clear", json={}).status_code == 403
    assert c.post("/api/tasks", json={}).status_code == 403
    c.headers.update(HEADERS)
    assert c.post(CONTROL + "/test?extra=1", json={}).status_code == 403
    for raw in (
        '{"api_key":"' + SECRET,
        json.dumps({"revision": 9, "api_key": SECRET}),
        '{"api_key":"' + SECRET + '","api_key":"x"}',
        "[" * 1600 + SECRET,
    ):
        r = c.post(CONTROL + "/test", content=raw, headers={"Content-Type": "application/json"})
        assert r.status_code == 422 and SECRET not in r.text
    for extra in (
        {"base_url": "https://127.0.0.1"},
        {"provider": "http://169.254.169.254"},
        {"provider": []},
        {"api_key": "short"},
        {"api_key": SECRET + "\n"},
        {"api_key": [SECRET]},
        {"model": SECRET},
        {"model": "https://external.invalid"},
        {"model": ["bad"]},
        {"model": "a" * 151},
    ):
        params = {"provider": "openai", "api_key": SECRET, "model": MODEL, **extra}
        assert _post(c, "enable", **params).status_code == 422
    assert not _settings(c)["enabled"]


def test_explicit_enable_clear_credentials_and_fresh_process(desk):
    c = desk
    initial = _settings(c)
    assert not initial["enabled"] and initial["model"] == "" and initial["provider"] == "openai"
    assert c.get("/api/session").json()["local_models"]
    assert not c.get("/api/session").json()["remote_enabled"]
    snapshot = _enable(c)
    assert snapshot["enabled"] and snapshot["model"] == MODEL
    assert c.get("/api/session").json()["remote_enabled"]
    assert _post(c, "clear", revision=initial["revision"]).status_code == 409
    for action in ("test", "models", "enable"):
        for key in ("", SECRET):
            response = _post(c, action, provider="deepseek", model=MODEL, api_key=key)
            assert response.status_code == 422
    assert _post(c, "enable", provider="deepseek", model=SECRET, api_key=OTHER).status_code == 422
    assert _settings(c) == snapshot
    again = _enable(c, "openai", "")
    assert again["revision"] != snapshot["revision"]
    changed = _enable(c, "deepseek", OTHER)
    assert changed["provider"] == "deepseek"
    assert not _post(c, "clear").raise_for_status().json()["enabled"]
    assert not c.get("/api/session").json()["remote_enabled"]
    assert _post(c, "models", provider="deepseek").status_code == 422
    _enable(c)
    with _client(create_local_app()) as fresh:
        assert not _settings(fresh)["enabled"]


@pytest.mark.parametrize(
    ("provider", "base"),
    [
        ("openai", "https://api.openai.com/v1"),
        ("deepseek", "https://api.deepseek.com"),
        ("openrouter", "https://openrouter.ai/api/v1"),
    ],
)
def test_list_and_test_use_fixed_destinations_and_no_repository(desk, monkeypatch, provider, base):
    seen = []

    def handle(_, request):
        seen.append(str(request.url))
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        assert request.headers["Accept-Encoding"] == "identity"
        if request.method == "GET":
            assert not request.read()
            ids = [MODEL, "a/a-chat:free", SECRET, "invalid id", MODEL, "https://bad", None]
            return httpx.Response(200, json={"data": [{"id": name} for name in ids]})
        body = json.loads(request.read())
        assert body["model"] == MODEL
        assert body["messages"] == [{"role": "user", "content": "Reply only with OK."}]
        if provider == "openai":
            assert body["max_completion_tokens"] == 96 and body["store"] is False
        else:
            assert body["max_tokens"] == 96
        return _reply(f"OK {SECRET}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    before = _settings(desk)
    args = {"provider": provider, "api_key": SECRET}
    listed = _post(desk, "models", **args).raise_for_status().json()
    assert listed == {"models": ["a/a-chat:free", MODEL]}
    assert _post(desk, "test", model=MODEL, **args).raise_for_status().json() == {"ok": True}
    assert _settings(desk) == before
    assert _post(desk, "test", model=MODEL, provider=provider).status_code == 422
    _enable(desk, provider)
    assert _post(desk, "test", model=MODEL, provider=provider).status_code == 200
    assert seen == [base + "/models", base + "/chat/completions", base + "/chat/completions"]


def test_no_retry_redirect_reflection_or_partial_test_success(desk, monkeypatch):
    failures = [
        httpx.Response(302, headers={"Location": "https://127.0.0.1/" + SECRET}),
        httpx.Response(401, text=SECRET),
        httpx.Response(429, text=SECRET),
        httpx.Response(200, text=SECRET),
        httpx.Response(200, text="a" * 65537),
        httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {}}]}),
        _reply("  "),
        httpx.ReadTimeout(SECRET),
    ]
    seen = []

    def handle(_, request):
        assert request.url.host == "api.openai.com"
        item = failures[len(seen)]
        seen.append(request.url)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    for index, _ in enumerate(failures):
        r = _post(desk, "test", provider="openai", model=MODEL, api_key=SECRET)
        assert r.status_code == 502 and len(seen) == index + 1
    assert not _settings(desk)["enabled"]


@pytest.mark.parametrize("outcome", ["complete", "revoked", "echo", "escaped"])
def test_real_project_preview_receipt_worker_and_revocation(desk, monkeypatch, outcome):
    c = desk
    provider = "deepseek" if outcome == "revoked" else "openai"
    key = ESCAPED if outcome == "escaped" else SECRET
    first = threading.Event()
    resume = threading.Event()
    calls = []

    def handle(_, request):
        assert request.headers["Authorization"] == f"Bearer {key}"
        doc = json.loads(request.read())
        assert doc["model"] == MODEL
        if provider == "openai":
            assert doc["store"] is False and doc["max_completion_tokens"] > 96
        else:
            assert doc["thinking"] == {"type": "disabled"} and doc["max_tokens"] > 96
        payload = json.loads(doc["messages"][-1]["content"])
        calls.append(payload)
        if len(calls) == 1:
            if outcome == "revoked":
                first.set()
                assert resume.wait(10)
            text = key if outcome in ("echo", "escaped") else "核对费用"
            return _reply(json.dumps({"paths": ["billing.py"], "plan": [text]}))
        edit = {"path": "billing.py", "before": "return cost", "after": "return cost + 1"}
        return _reply(json.dumps({"summary": "增加费用", "edits": [edit]}))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("billing.py", "def total(cost):\n    return cost\n")
        z.writestr("omit.py", "marker = 'do_not_send_123'\n")
    repo = c.post("/api/repos", files={"file": ("shop.zip", stream.getvalue())}).json()
    query = dict(
        repo_id=repo["id"],
        prompt="请给 billing.py 的 total 增加一元费用。",
        excluded_paths=["omit.py"],
    )
    assert c.post("/api/context/preview", json=query).status_code == 409
    _enable(c, provider, key)
    old = c.post("/api/context/preview", json=query).raise_for_status().json()
    assert old["provider"] == provider and old["model"] == MODEL
    idem = {"Idempotency-Key": "desktop-project"}
    task = dict(query, mode="remote", context_digest=old["digest"])
    assert c.post("/api/tasks", headers=idem, json=task).status_code == 422
    task["confirm_remote"] = True
    _enable(c, provider, key)
    assert c.post("/api/tasks", headers=idem, json=task).status_code == 409
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    task["context_digest"] = preview["digest"]
    assert not calls
    response = c.post("/api/tasks", headers=idem, json=task).raise_for_status()
    url = "/api/tasks/" + response.json()["id"]
    if outcome == "revoked":
        try:
            assert first.wait(10)
            _post(c, "clear").raise_for_status()
        finally:
            resume.set()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = c.get(url).raise_for_status().json()
        if result["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert "do_not_send_123" not in str(calls)
    assert json.dumps(key)[1:-1] not in json.dumps((result, calls, c.get(url + "/events").json()))
    assert c.get(url + "/context").json()["digest"] == preview["digest"]
    if outcome == "complete":
        assert result["status"] == "pending_review"
        assert "+    return cost + 1" in result["diff"]
        assert len(calls) == c.get("/api/quota").json()["used"] == 2
    else:
        assert result["status"] == "failed" and len(calls) == 1
