"""Read-only coverage preview, using real HTTP handlers on a synthetic imported ZIP."""

import io
import zipfile
from dataclasses import dataclass, replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import uid
from sqlalchemy import event

PRE = "/api/context/preview"
COV = "/api/context/coverage"
KEYS = {k: uid() for k in ("author", "peer", "reviewer", "other")}
HIDDEN = "archive/invisible.py"
PRIVATE = "SOURCE_TEXT_MUST_NOT_APPEAR"
FILES = {
    "core/__init__.py": "",
    "core/ledger.py": "class Ledger:\n    def reserve(self, amount):\n        return max(0, amount)\n",
    "core/cost.py": f"def unit_price(quantity):\n    # {PRIVATE}\n    return quantity * 2\n",
    "east/clock.py": "def tick_now():\n    return 1\n",
    "west/clock.py": "def tick_now():\n    return 2\n",
    HIDDEN: "def private_counter():\n    return 'excluded_marker_00'\n",
    "core/wide.py": "def compute_margin():\n    # " + ("x" * 1250) + "\n    return 9\n",
    "core/bulk.py": "def aggregate_buckets():\n"
    + ("    # " + "a" * 180 + "\n") * 90
    + "    return 100\n",
    **{f"zone{i}/daily.py": f"def daily_run():\n    return {i}\n" for i in range(7)},
}


def auth(actor="author"):
    return {"Authorization": "Bearer " + KEYS[actor]}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@dataclass
class Lab:
    c: TestClient
    cfg: Config
    rid: str

    def preview(self, prompt, pins=(), exclude=(HIDDEN,)):
        query = dict(
            repo_id=self.rid, prompt=prompt, pinned_paths=list(pins), excluded_paths=list(exclude)
        )
        view = ok(self.c.post(PRE, json=query, headers=auth()))
        return dict(query, context_digest=view["digest"]), view

    def check(self, body):
        response = self.c.post(COV, json=body, headers=auth())
        report = ok(response)
        assert set(report) == {"digest", "items", "omitted"}
        assert report["digest"] == body["context_digest"]
        assert len(report["items"]) <= 16
        for forbidden in (PRIVATE, "excluded_marker_00", self.cfg.base_url, *KEYS.values()):
            assert forbidden not in response.text
        for item in report["items"]:
            assert set(item) == {"mention", "kind", "state", "total", "candidates"}
            assert len(item["candidates"]) == min(item["total"], 5)
            for candidate in item["candidates"]:
                assert set(candidate) == {
                    "path",
                    "symbol",
                    "start",
                    "end",
                    "planning",
                    "reserved",
                    "pinned",
                    "can_pin",
                }
                assert candidate["path"] not in body["excluded_paths"]
        return report

    def mentions(self, prompt, **options):
        body, _ = self.preview(prompt, **options)
        report = self.check(body)
        assert report["omitted"] == 0
        return {item["mention"]: item for item in report["items"]}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("network request in read-only context coverage")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    cfg = Config(
        database=f"sqlite:///{tmp_path}/coverage.db",
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture-a",
        base_url="https://fixture.invalid/v1",
        daily_call_limit=2,
        keys={
            KEYS["author"]: Principal("alpha", "Alice", "developer"),
            KEYS["peer"]: Principal("alpha", "Ben", "developer"),
            KEYS["reviewer"]: Principal("alpha", "Cora", "reviewer"),
            KEYS["other"]: Principal("beta", "Alice", "developer"),
        },
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for path, source in FILES.items():
            z.writestr("demo/" + path, source)
    with TestClient(create_app(cfg)) as client:
        repo = ok(
            client.post(
                "/api/repos", headers=auth(), files={"file": ("coverage.zip", buffer.getvalue())}
            ),
            201,
        )
        yield Lab(client, cfg, repo["id"])


def unique(item):
    assert item["state"] == "unique" and item["total"] == 1
    return item["candidates"][0]


def test_author_bound_scope_and_cross_tenant_status(lab):
    body, preview = lab.preview("请核对 `unit_price` 的参数。")
    assert lab.c.post(COV, json=body).status_code == 401
    for actor, status in (("reviewer", 403), ("other", 404), ("peer", 409)):
        response = lab.c.post(COV, json=body, headers=auth(actor))
        assert response.status_code == status
        assert PRIVATE not in response.text and preview["digest"] not in response.text
    peer_query = {k: v for k, v in body.items() if k != "context_digest"}
    own = ok(lab.c.post(PRE, json=peer_query, headers=auth("peer")))
    assert own["digest"] != body["context_digest"]
    peer_body = dict(body, context_digest=own["digest"])
    assert ok(lab.c.post(COV, json=peer_body, headers=auth("peer")))["digest"] == own["digest"]


def test_stale_confirmation_and_invalid_inputs(lab):
    body, _ = lab.preview("请确认 `unit_price`。")
    for changes in (
        {"context_digest": "0" * 64},
        {"prompt": body["prompt"] + "补充测试"},
        {"excluded_paths": []},
        {"pinned_paths": ["core/cost.py"]},
    ):
        assert lab.c.post(COV, headers=auth(), json={**body, **changes}).status_code == 409
    for changes in (
        {"context_digest": "bad"},
        {"pinned_paths": [HIDDEN]},
        {"excluded_paths": ["missing.py"]},
        {"prompt": "a"},
        {"unknown": 1},
    ):
        assert lab.c.post(COV, headers=auth(), json={**body, **changes}).status_code == 422
    missing = {k: v for k, v in body.items() if k != "context_digest"}
    assert lab.c.post(COV, json=missing, headers=auth()).status_code == 422
    for cfg in (
        replace(lab.cfg, model="fixture-b"),
        replace(lab.cfg, provider="off", base_url="", model=""),
    ):
        with TestClient(create_app(cfg)) as changed:
            assert changed.post(COV, json=body, headers=auth()).status_code == 409


def test_exact_qualified_symbol_file_and_case_sensitive_resolution(lab):
    items = lab.mentions(
        "核对 `Ledger.reserve`、`reserve`、`ledger.reserve`、`core/ledger.py` 和 `Ledger.py`。"
    )
    method = unique(items["Ledger.reserve"])
    assert items["Ledger.reserve"]["kind"] == "symbol"
    assert (method["path"], method["symbol"], method["start"], method["end"]) == (
        "core/ledger.py",
        "Ledger.reserve",
        2,
        3,
    )
    assert unique(items["reserve"]) == method
    assert items["ledger.reserve"]["state"] == items["Ledger.py"]["state"] == "missing"
    file = unique(items["core/ledger.py"])
    assert items["core/ledger.py"]["kind"] == "path"
    assert (file["symbol"], file["start"], file["end"]) == (None, 1, 3)


def test_exclusions_change_ambiguity_without_revealing_hidden_matches(lab):
    query = "比较 `clock.py`、`tick_now`、`west/clock.py`、`private_counter` 和 `archive/invisible.py`。"
    items = lab.mentions(query)
    for name in ("clock.py", "tick_now"):
        row = items[name]
        assert row["state"] == "ambiguous" and row["total"] == 2
        assert {c["path"] for c in row["candidates"]} == {"east/clock.py", "west/clock.py"}
    assert unique(items["west/clock.py"])["path"] == "west/clock.py"
    restricted = lab.mentions(query, exclude=(HIDDEN, "west/clock.py"))
    for name in ("clock.py", "tick_now"):
        assert unique(restricted[name])["path"] == "east/clock.py"
    for name in ("west/clock.py", "private_counter", HIDDEN):
        assert restricted[name]["state"] == "missing"
        assert restricted[name]["total"] == 0 and not restricted[name]["candidates"]
    assert unique(lab.mentions(query, exclude=())["private_counter"])["path"] == HIDDEN


def test_empty_file_has_no_coverage_and_cannot_be_pinned(lab):
    candidate = unique(lab.mentions("检查 `core/__init__.py` 文件。")["core/__init__.py"])
    assert candidate == dict(
        path="core/__init__.py",
        symbol=None,
        start=0,
        end=0,
        planning="none",
        reserved="none",
        pinned=False,
        can_pin=False,
    )


@pytest.mark.parametrize(
    ("path", "name", "end", "planning", "reserved"),
    [
        ("core/cost.py", "unit_price", 3, "full", "full"),
        ("core/wide.py", "compute_margin", 3, "partial", "full"),
        ("core/bulk.py", "aggregate_buckets", 92, "partial", "partial"),
    ],
)
def test_reserved_window_is_separate_from_planning_snippet(
    lab, path, name, end, planning, reserved
):
    query = f"核对 `{name}` 和 `{path}`。"
    initial = lab.mentions(query)
    candidate = unique(initial[name])
    assert candidate["can_pin"] and not candidate["pinned"] and candidate["reserved"] == "none"
    body, preview = lab.preview(query, pins=[path])
    assert preview["pinned_paths"] == [path]
    if path == "core/wide.py":
        assert len(next(e for e in preview["evidence"] if e["path"] == path)["snippet"]) == 1100
    items = {item["mention"]: item for item in lab.check(body)["items"]}
    for mention in (name, path):
        candidate = unique(items[mention])
        assert candidate["pinned"] and candidate["path"] == path
        assert (candidate["start"], candidate["end"]) == (1, end)
        assert (candidate["planning"], candidate["reserved"]) == (planning, reserved)


def test_result_caps_count_real_candidates_and_excess_mentions(lab):
    query = "请核对 " + "、".join(
        f"`{name}`" for name in ["daily.py", "daily_run", *(f"absent_name_{i}" for i in range(16))]
    )
    body, _ = lab.preview(query)
    result = lab.check(body)
    assert len(result["items"]) == 16 and result["omitted"] == 2
    for item in result["items"][:2]:
        assert item["total"] == 7 and item["state"] == "ambiguous"
        assert len({c["path"] for c in item["candidates"]}) == 5


def test_read_only_does_not_authorize_or_invalidate_preview(lab):
    body, preview = lab.preview("请复核 `unit_price` 的实现。", pins=["core/cost.py"])
    with lab.c.app.state.sessions() as db:
        engine = db.get_bind()
    writes = []

    def trace(conn, cursor, sql, params, ctx, many):
        if ctx.isinsert or ctx.isupdate or ctx.isdelete:
            writes.append(sql)

    event.listen(engine, "after_cursor_execute", trace)
    try:
        assert lab.check(body) == lab.check(body)
    finally:
        event.remove(engine, "after_cursor_execute", trace)
    assert not writes
    assert ok(lab.c.get("/api/tasks", headers=auth())) == []
    assert ok(lab.c.get("/api/quota", headers=auth()))["used"] == 0
    headers = {**auth(), "Idempotency-Key": uid()}
    request = dict(body, mode="remote")
    assert lab.c.post("/api/tasks", headers=headers, json=request).status_code == 422
    task = ok(
        lab.c.post("/api/tasks", headers=headers, json=dict(request, confirm_remote=True)), 202
    )
    assert task["context_digest"] == preview["digest"]
    assert ok(lab.c.get(f"/api/tasks/{task['id']}/context", headers=auth())) == preview
