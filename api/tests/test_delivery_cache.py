"""The shell revalidates. Only deploy-versioned assets are immutable."""

import pytest
from fastapi.testclient import TestClient
from repomind import api
from repomind.config import Config

JS = "/assets/DecisionLab-Ab30_2-X.js"
CSS = "/assets/index-QWERty12.css"
STATIC = "public, max-age=31536000, immutable"


@pytest.fixture
def client(tmp_path, monkeypatch):
    dist = tmp_path / "web" / "dist"
    (dist / "assets").mkdir(parents=True)
    for name in (
        "index.html",
        "mark.svg",
        "assets/plain.js",
        "assets/fake-abc.js",
        "page.html",
        "assets/index-abcdefgh.html",
        JS[1:],
        CSS[1:],
    ):
        (dist / name).write_text("fixture data", encoding="utf8")
    monkeypatch.setattr(api, "__file__", str(tmp_path / "api" / "repomind" / "api.py"))
    cfg = Config(database=f"sqlite:///{tmp_path}/delivery.db", embedded=False, demo=True)
    with TestClient(api.create_app(cfg)) as c:
        yield c, dist


@pytest.mark.parametrize("asset", [JS, CSS])
def test_hash_only_and_conditional_hit(client, asset):
    c, _ = client
    result = c.get(asset)
    assert result.status_code == 200 and result.headers["cache-control"] == STATIC
    assert result.headers["x-content-type-options"] == "nosniff"
    head = c.head(asset + "?x=1")
    assert not head.content and head.headers["cache-control"] == STATIC
    hit = c.get(asset, headers={"If-None-Match": result.headers["etag"]})
    assert hit.status_code == 304 and hit.headers["cache-control"] == STATIC


@pytest.mark.parametrize(
    "asset",
    [
        "/",
        "/index.html",
        "/page.html",
        "/mark.svg",
        "/assets/plain.js",
        "/assets/fake-abc.js",
        "/assets/index-abcdefgh.html",
    ],
)
def test_mutable_revalidates(client, asset):
    c, _ = client
    r = c.get(asset)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    hit = c.get(asset, headers={"If-None-Match": r.headers["etag"]})
    assert hit.status_code == 304 and hit.headers["cache-control"] == "no-cache"


def test_missing_chunk_restored_and_shell_replaced(client):
    c, dist = client
    url = "/assets/InboxView-12345678.js"
    first = c.get(url)
    assert first.status_code == 404 and first.headers["cache-control"] == "no-store"
    (dist / url[1:]).write_text("restored", encoding="utf8")
    assert c.get(url).headers["cache-control"] == STATIC
    old = c.get("/")
    (dist / "index.html").write_text("new deployment", encoding="utf8")
    fresh = c.get("/", headers={"If-None-Match": old.headers["etag"]})
    assert fresh.text == "new deployment" and fresh.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    "url",
    [
        "/api/health",
        "/api/session",
        "/api/tasks",
        "/api/not-found",
        "/api/assets/index-HASH1234.js",
    ],
)
def test_no_api_storage(client, url):
    c, _ = client
    assert c.get(url).headers["cache-control"] == "no-store"
