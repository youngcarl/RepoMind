"""Rehearsal is an author-scoped dry run, not another model call or new grant."""

from dataclasses import dataclass, replace
from io import BytesIO
from math import factorial
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.flow import _context
from repomind.provider import Remote
from sqlalchemy import event

PREVIEW = "/api/context/preview"
URL = "/api/context/rehearsal"
COVERAGE = "/api/context/coverage"
DEV, PEER, REVIEWER, FOREIGN = (k * 32 for k in "abcz")
KEYS = {
    DEV: Principal("alpha", "Alex", "developer"),
    PEER: Principal("alpha", "Ben", "developer"),
    REVIEWER: Principal("alpha", "Casey", "reviewer"),
    FOREIGN: Principal("beta", "Alex", "developer"),
}
HIDDEN = "archive/ledger.py"
PINS = ["policies/one.md", "policies/two.md"]
LARGE = "core/ledger.py"
SMALL = "core/fee.py"
FILES = {
    HIDDEN: "def credit_total():\n    return 'EXCLUDED_BODY_9001'\n",
    LARGE: "def credit_total(balance):\n"
    + "".join(f"    # {i:04d} {'a' * 150}\n" for i in range(93))
    + "    return balance\n",
    SMALL: "def fixed_fee():\n    return 12\n",
    **{
        path: "".join(f"{i:04d} 不可披露的原文🧪{'核' * 123}\n" for i in range(100))
        for path in PINS
    },
    **{f"zone{i}/slot.py": f"def shared_rule():\n    return {i}\n" for i in range(8)},
}


def auth(who=DEV):
    return {"Authorization": "Bearer " + who}


@dataclass
class Lab:
    c: TestClient
    cfg: Config
    rid: str

    def signed(self, prompt="核对 `credit_total` 的计价规则。", pins=(), actor=DEV):
        query = dict(
            repo_id=self.rid, prompt=prompt, pinned_paths=list(pins), excluded_paths=[HIDDEN]
        )
        preview = self.c.post(PREVIEW, json=query, headers=auth(actor)).raise_for_status().json()
        return dict(query, context_digest=preview["digest"]), preview

    def check(self, body, preview):
        response = self.c.post(URL, json=body, headers=auth()).raise_for_status()
        assert response.headers["cache-control"] == "no-store"
        assert all(
            s not in response.text
            for s in (
                "EXCLUDED_BODY_9001",
                "不可披露的原文",
                "return balance",
                HIDDEN,
                self.cfg.base_url,
                *KEYS,
            )
        )
        result = response.json()
        assert set(result) == {
            "digest",
            "permutations",
            "omitted",
            "unresolved",
            "baseline",
            "alternative",
        }
        assert result["digest"] == preview["digest"]
        coverage = self.c.post(COVERAGE, json=body, headers=auth()).raise_for_status().json()
        unique = {
            item["mention"]: item["candidates"][0]
            for item in coverage["items"]
            if item["state"] == "unique"
        }
        assert result["omitted"] == coverage["omitted"]
        assert result["unresolved"] == len(coverage["items"]) - len(unique)
        pins = preview.get("pinned_paths", [])
        initial = list(
            dict.fromkeys(r["path"] for r in preview["evidence"] if r["path"] not in pins)
        )[:6]
        assert result["permutations"] == factorial(len(initial))
        for label in ("baseline", "alternative"):
            plan = result[label]
            if label == "alternative" and plan is None:
                continue
            assert set(plan) == {"rows", "characters", "targets", "payload"}
            ordered = [r["path"] for r in plan["rows"]]
            assert ordered[: len(pins)] == pins
            free = ordered[len(pins) :]
            assert sorted(free) == sorted(initial)
            if label == "baseline":
                assert free == initial
            allowed = {p: text for p, text in FILES.items() if p not in body["excluded_paths"]}
            # Compare with the real editor windowing function, not an independent budget estimate.
            wire = _context(allowed, free, preview["evidence"], preview.get("pinned_windows", ()))
            assert list(wire) == [r["path"] for r in plan["rows"] if r["chosen"]]
            assert plan["characters"] == sum(map(len, wire.values())) <= 26000
            for row in plan["rows"]:
                assert set(row) == {"path", "pinned", "source", "chosen", "start", "end", "state"}
                path = row["path"]
                text = wire.get(path, "")
                assert row["pinned"] is (path in pins)
                assert row["source"] == len(allowed[path])
                assert row["chosen"] == len(text) <= 11000
                if text:
                    start = allowed[path].index(text)
                    assert row["start"] == allowed[path].count("\n", 0, start) + 1
                    assert row["end"] == allowed[path].count("\n", 0, start + len(text) - 1) + 1
                    assert row["state"] in ("whole", "window", "trimmed")
                else:
                    assert row["start"] == row["end"] == 0 and row["state"] in ("budget", "slots")
            assert {r["mention"] for r in plan["targets"]} == set(unique)
            for item in plan["targets"]:
                assert set(item) == {"mention", "path", "planning", "editing"}
                candidate = unique[item["mention"]]
                assert (
                    item["path"] == candidate["path"] and item["planning"] == candidate["planning"]
                )
                if item["path"] not in wire:
                    assert item["editing"] == "none"
                elif wire[item["path"]] == allowed[item["path"]]:
                    assert item["editing"] == "full"
        return result


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("dry run must not initiate inference or network I/O")

    monkeypatch.setattr(Remote, "ask", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    cfg = Config(
        database=f"sqlite:///{tmp_path}/lab.db",
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid",
        keys=KEYS,
        daily_call_limit=2,
    )
    bundle = BytesIO()
    with ZipFile(bundle, "w") as z:
        for path, text in FILES.items():
            z.writestr("repo/" + path, text)
    with TestClient(create_app(cfg)) as c:
        repo = (
            c.post("/api/repos", headers=auth(), files={"file": ("lab.zip", bundle.getvalue())})
            .raise_for_status()
            .json()
        )
        assert {r["path"] for r in repo["files"]} == set(FILES)
        yield Lab(c, cfg, repo["id"])


def test_author_scope_permissions_and_route_drift(lab):
    body, preview = lab.signed()
    assert lab.c.post(URL, json=body).status_code == 401
    for who, status in ((REVIEWER, 403), (PEER, 409), (FOREIGN, 404)):
        response = lab.c.post(URL, json=body, headers=auth(who))
        assert response.status_code == status and preview["digest"] not in response.text
    peer, _ = lab.signed(actor=PEER)
    assert peer["context_digest"] != body["context_digest"]
    assert (
        lab.c.post(URL, json=peer, headers=auth(PEER)).raise_for_status().json()["digest"]
        == peer["context_digest"]
    )
    for config in (
        replace(lab.cfg, model="changed"),
        replace(lab.cfg, provider="off", model="", base_url=""),
    ):
        with TestClient(create_app(config)) as changed:
            assert changed.post(URL, json=body, headers=auth()).status_code == 409


def test_reject_any_preview_drift_or_invalid_request(lab):
    body, _ = lab.signed()
    for delta in (
        dict(prompt=body["prompt"] + "补测"),
        dict(excluded_paths=[]),
        dict(pinned_paths=[SMALL]),
        dict(context_digest="0" * 64),
    ):
        assert lab.c.post(URL, json={**body, **delta}, headers=auth()).status_code == 409
    for delta in (
        dict(context_digest="bad"),
        dict(unknown=1),
        dict(pinned_paths=[HIDDEN]),
        dict(pinned_paths=[SMALL, SMALL]),
        dict(pinned_paths=[*PINS, SMALL]),
        dict(excluded_paths=["unknown.py"]),
        dict(prompt="文" * 1501),
    ):
        assert lab.c.post(URL, json={**body, **delta}, headers=auth()).status_code == 422
    body.pop("context_digest")
    assert lab.c.post(URL, json=body, headers=auth()).status_code == 422


def test_reserved_unicode_windows_and_total_budget_match_actual_context(lab):
    prompt = (
        "核对 `credit_total` 和 `core/ledger.py` 的 credit_total 库存规则，并比较 `fixed_fee`。"
    )
    body, view = lab.signed(prompt, pins=reversed(PINS))
    result = lab.check(body, view)
    assert result["baseline"]["characters"] == 26000
    rows = result["baseline"]["rows"]
    assert [(row["path"], row["chosen"], row["state"]) for row in rows[:2]] == [
        (path, 11000, "window") for path in PINS
    ]
    assert any(row["state"] == "trimmed" and row["path"] == LARGE for row in rows)
    assert result["unresolved"] == 0


def test_six_slots_leave_ranked_files_out_and_partial_ambiguity(lab):
    body, view = lab.signed(
        "比较 `shared_rule`、`slot.py` 和 `zone7/slot.py`，忽略 `absent_method`。", pins=PINS
    )
    result = lab.check(body, view)
    assert result["permutations"] == 720 and result["unresolved"] == 3
    assert [r["state"] for r in result["baseline"]["rows"]] == ["window"] * 2 + ["whole"] * 4 + [
        "slots"
    ] * 2


def test_no_match_and_unresolved_reference_cap(lab):
    body, view = lab.signed(" ".join(f"`zqxvqxvzq{chr(97 + i)}zqw`" for i in range(19)))
    result = lab.check(body, view)
    assert result["omitted"] == 3 and result["unresolved"] == 16
    assert result["permutations"] == 1 and result["alternative"] is None
    assert result["baseline"]["payload"]["source_json"] == 2
    assert result["baseline"]["payload"]["repair_extra_max"] == 0
    assert result["baseline"] == dict(
        characters=0, rows=[], targets=[], payload=result["baseline"]["payload"]
    )


def test_repeat_read_only_preserves_receipt_without_grant_or_charge(lab):
    body, view = lab.signed("核对 `fixed_fee` 与 `credit_total`。", pins=[SMALL])
    c = lab.c
    with c.app.state.sessions() as db:
        engine = db.get_bind()
    operations = []

    def watch(conn, cursor, sql, params, ctx, many):
        operations.append(sql.lstrip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", watch)
    try:
        first = c.post(URL, json=body, headers=auth()).raise_for_status().json()
        assert first == c.post(URL, json=body, headers=auth()).raise_for_status().json()
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert set(operations) == {"SELECT"}
    assert c.get("/api/quota", headers=auth()).json()["used"] == 0
    assert c.get("/api/tasks", headers=auth()).json() == []
    assert first == lab.check(body, view)
    task = dict(body, mode="remote")
    headers = {**auth(), "Idempotency-Key": "rehearsal-confirm-1"}
    assert c.post("/api/tasks", json=task, headers=headers).status_code == 422
    response = c.post("/api/tasks", json=dict(task, confirm_remote=True), headers=headers)
    assert response.status_code == 202 and response.json()["context_digest"] == view["digest"]
    assert c.get("/api/quota", headers=auth()).json()["used"] == 0
