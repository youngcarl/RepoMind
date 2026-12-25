"""Baseline call compatibility. Parse snapshots; never import or execute their modules."""

import json
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import sandbox
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.proposal import Proposal
from repomind.sample import SAMPLE_FILES
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt, Repo, Task, TaskScope
from repomind.worker import work_once
from sqlalchemy import event

DEV, PEER, REVIEW, OTHER = (c * 32 for c in "abcz")
TEAM = {
    DEV: Principal("team", "Alex", "developer"),
    PEER: Principal("team", "Ben", "developer"),
    REVIEW: Principal("team", "Casey", "reviewer"),
    OTHER: Principal("elsewhere", "Alex", "developer"),
}
PRICING = "shop/pricing.py"
EDIT = dict(path=PRICING, before="def quote(order: Order)", after="def quote(*, order: Order)")


def sha(patch):
    return sha256(patch.encode()).hexdigest()


def project(before, changes):
    from repomind.call_impact import analyze

    after = {**before, **changes}
    proposal = Proposal(
        "a" * 32,
        "b" * 32,
        digest(before),
        sha(sandbox._patch(before, after)[1]),
        before.copy(),
        after.copy(),
    )
    result = analyze(proposal)
    assert proposal.before == before and proposal.after == after
    assert result == dict(
        task_id=proposal.task_id,
        repo_id=proposal.repo_id,
        revision=digest(before),
        candidate_revision=digest(after),
        patch_sha256=proposal.patch_sha256,
        changed=sorted(k for k in before if before[k] != after[k]),
        unparsed=result["unparsed"],
        omitted=result["omitted"],
        items=result["items"],
    )
    for row in result["items"]:
        assert set(row) == {"path", "name", "before", "after", "calls", "omitted"}
        assert type(row["omitted"]) is int and row["omitted"] >= 0
        for entry in (row["before"], row["after"]):
            if entry is not None:
                assert set(entry) == {"line", "signature"}
                assert type(entry["line"]) is int and entry["line"] > 0 and entry["signature"]
        assert all(set(c) == {"path", "line", "status"} for c in row["calls"])
    return result


def calls(row):
    return sorted((c["path"], c["line"], c["status"]) for c in row["calls"])


def test_import_forms_and_only_original_calls_even_if_callers_changed_too():
    target = "pkg/math_ops.py"
    before = {
        target: "def charge(rate):\n    return rate\n\ncharge(5)\n",
        "pkg/__init__.py": "",
        "pkg/panel.py": "from .math_ops import charge as total\ntotal(rate=5)\n",
        "public.py": "from pkg.math_ops import charge\ncharge(5)\n",
        "internal.py": "import pkg.math_ops as costs\ncosts.charge(5)\n",
        "report.py": "from pkg.math_ops import charge as pay\npay(9)\n",
        "other.py": "def charge(rate): return rate\ncharge(5)\n",
        "late.py": "# caller added only in candidate\n",
    }
    result = project(
        before,
        {
            target: "def charge(*, rate):\n    return rate\n",
            "public.py": "from pkg.math_ops import charge\ncharge(rate=5)\n",
            "late.py": "from pkg.math_ops import charge\ncharge(7)\n",
        },
    )
    (row,) = result["items"]
    assert row["name"] == "charge" and row["path"] == target
    assert calls(row) == sorted(
        [
            (target, 4, "incompatible"),
            ("public.py", 2, "incompatible"),
            ("internal.py", 2, "incompatible"),
            ("pkg/panel.py", 2, "compatible"),
            ("report.py", 2, "incompatible"),
        ]
    )


@pytest.mark.parametrize(
    "before,after,arguments,expected",
    [
        ("x, y=1", "x, /, y=1", "x=4", "incompatible"),
        ("x=1, /, **kw", "x=1, /", "x=4", "incompatible"),
        ("x, **kw", "x=1, /, **kw", "x=4", "compatible"),
        ("x, **kw", "x, /, **kw", "x=4", "incompatible"),
        ("x, /, **kw", "x, **kw", "1, x=4", "incompatible"),
        ("x, y=1", "x, /, y=1", "4,y=3", "compatible"),
        ("x, *, y=1", "x, *, y", "4", "incompatible"),
        ("x, *, y=1", "x, *, y", "4,y=2", "compatible"),
        ("x, y", "x, z", "1,y=2", "incompatible"),
        ("x, y", "x, z", "1,2", "compatible"),
        ("x, *extra", "x", "2,3,4", "incompatible"),
        ("x, **labels", "x", "3,zone=1", "incompatible"),
        ("x", "x, **labels", "3,zone=1", "baseline_invalid"),
        ("x, y", "x", "3", "baseline_invalid"),
        ("x, y", "x, y=1", "1,x=2", "baseline_invalid"),
        ("x", "x, y", "*values", "unknown"),
        ("x", "x, y", "**params", "unknown"),
    ],
)
def test_binding_uses_old_and_new_signatures_without_executing(before, after, arguments, expected):
    def module(parameters):
        return f"def fn({parameters}):\n    raise RuntimeError('UNEXECUTED')\n"

    report = project(
        {"fees.py": module(before), "entry.py": f"from fees import fn\nfn({arguments})\n"},
        {"fees.py": module(after)},
    )
    (item,) = report["items"]
    assert calls(item) == [("entry.py", 2, expected)]
    assert "UNEXECUTED" not in str(report)


def test_async_toggle_removed_function_and_decorated_contract():
    before = (
        "def get_price(x): return x\n"
        "async def load(x): return x\n"
        "def discarded(): pass\n"
        "@wrap\ndef wrapped(x): return x\n"
    )
    after = (
        "async def get_price(x): return x\n"
        "def load(x): return x\n"
        "@wrap\ndef wrapped(x,y): return x\n"
    )
    users = "from fees import get_price, load, discarded, wrapped\nget_price(2)\nload(2)\ndiscarded()\nwrapped(2)\n"
    data = project({"fees.py": before, "users.py": users}, {"fees.py": after})
    items = {r["name"]: r for r in data["items"]}
    assert set(items) == {"get_price", "load", "discarded", "wrapped"}
    assert items["discarded"]["after"] is None
    assert calls(items["discarded"]) == [("users.py", 4, "removed")]
    assert calls(items["get_price"]) == [("users.py", 2, "async_changed")]
    assert calls(items["load"]) == [("users.py", 3, "async_changed")]
    assert calls(items["wrapped"]) == [("users.py", 5, "unknown")]


def test_ignore_annotation_and_default_values_private_nested_methods_and_new_functions():
    before = (
        "def public(x: int=1) -> int:\n    def nested(a): pass\n    return x\n"
        "def _helper(a): pass\nclass Store:\n    def charge(self, amount): pass\n"
    )
    after = (
        "def public(x: str='new') -> str:\n    def nested(): pass\n    return x+'!'\n"
        "def _helper(): pass\nclass Store:\n    def charge(self): pass\n"
        "def added(x, y): pass\n"
    )
    result = project({"app.py": before, "notes.md": "draft"}, {"app.py": after, "notes.md": "done"})
    assert result["unparsed"] == [] and result["items"] == [] and not result["omitted"]


def test_local_shadowing_and_wildcard_never_mark_an_unrelated_call_incompatible():
    before = {
        "costs.py": "def adjust(value): return value\n",
        "alias.py": "from costs import adjust as compute\ndef run(compute):\n    return compute(3)\ncompute(7)\n",
        "local.py": "from costs import adjust\ndef run():\n    adjust=other\n    return adjust(4)\n",
        "star.py": "from costs import *\nadjust(1)\n",
    }
    (row,) = project(before, {"costs.py": "def adjust(*, value): return value\n"})["items"]
    assert calls(row) == [("alias.py", 4, "incompatible")]


def test_default_expression_and_type_never_leak_into_display():
    before = {"api.py": "def query(x: SecretType='PRIVATE_BASE'): pass\n"}
    after = {"api.py": "def query(*, x: OtherType=load('PRIVATE_CANDIDATE')): pass\n"}
    (row,) = project(before, after)["items"]
    assert row["before"]["signature"] == "query(x=...)"
    assert row["after"]["signature"] == "query(*, x=...)"


def test_invalid_python_is_not_a_removed_api():
    invalid = "def foo(x:\n"
    valid = "def foo(x): pass\n"
    result = project(
        {"left.py": invalid, "right.py": valid}, {"left.py": valid, "right.py": invalid}
    )
    assert result["unparsed"] == ["left.py", "right.py"] and result["items"] == []


def test_risk_first_at_both_display_limits():
    names = [f"alpha{i:02d}" for i in range(64)] + ["zlast"]
    before = "".join(f"def {n}(value): return value\n" for n in names)
    after = before.replace("(value)", "(*, value)")
    callers = "from rates import zlast\n" + "zlast(value=1)\n" * 35 + "zlast(1)\n"
    source = {"rates.py": before, "app.py": callers}
    result = project(source, {"rates.py": after})
    assert result == project(dict(reversed(source.items())), {"rates.py": after})
    assert len(result["items"]) == 60 and result["omitted"] == 5
    first = result["items"][0]
    assert first["name"] == "zlast" and first["omitted"] == 6 and len(first["calls"]) == 30
    assert first["calls"][0] == dict(path="app.py", line=37, status="incompatible")
    assert all(c["status"] == "compatible" for c in first["calls"][1:])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


def test_demo_changes_business_logic_not_existing_public_contracts(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(cfg)) as c:
        task = c.get("/api/tasks").raise_for_status().json()[0]
        url = f"/api/tasks/{task['id']}/call-impact"
        result = c.get(url).raise_for_status().json()
        assert result["changed"] == ["shop/pricing.py", "tests/test_checkout.py"]
        assert result["items"] == result["unparsed"] == [] and result["omitted"] == 0
        assert result == c.get(url, headers={"X-Demo-Role": "reviewer"}).raise_for_status().json()


def auth(who):
    return {"Authorization": "Bearer " + who}


@pytest.fixture
def lab(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/api.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider="openai",
        base_url="https://fixture.invalid",
        model="fixture",
    )
    with TestClient(create_app(cfg)) as c:
        data = BytesIO()
        with ZipFile(data, "w") as z:
            for name, body in SAMPLE_FILES.items():
                z.writestr(name, body)
        repo = (
            c.post("/api/repos", headers=auth(DEV), files={"file": ("shop.zip", data.getvalue())})
            .raise_for_status()
            .json()
        )
        request = dict(
            repo_id=repo["id"],
            prompt="将 shop/pricing.py 的 quote 调整为仅关键字参数。",
            excluded_paths=["tests/test_checkout.py"],
        )
        preview = (
            c.post("/api/context/preview", json=request, headers=auth(DEV))
            .raise_for_status()
            .json()
        )
        task = (
            c.post(
                "/api/tasks",
                json=dict(
                    request, mode="remote", confirm_remote=True, context_digest=preview["digest"]
                ),
                headers={**auth(DEV), "Idempotency-Key": "call-impact-001"},
            )
            .raise_for_status()
            .json()
        )
        base = f"/api/tasks/{task['id']}"
        assert c.get(base + "/call-impact", headers=auth(DEV)).status_code == 409
        answers = [
            dict(paths=[PRICING], plan=["调整签名"]),
            dict(summary="仅关键字参数", edits=[EDIT]),
        ]

        def replay(request):
            assert (
                request.url.host == "fixture.invalid"
                and b"tests/test_checkout.py" not in request.content
            )
            text = json.dumps(answers.pop(0))
            return httpx.Response(
                200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
            )

        assert work_once(
            replace(cfg, key="fixture-worker", keys={}),
            c.app.state.sessions,
            httpx.MockTransport(replay),
        )
        assert not answers
        yield c, base, task["id"], repo


def test_local_baseline_calls_include_excluded_caller_without_sending_it(lab):
    c, base, tid, repo = lab
    url = base + "/call-impact"
    assert c.get(url).status_code == 401
    assert c.get(url, headers=auth(OTHER)).status_code == 404
    task = c.get(base, headers=auth(DEV)).raise_for_status().json()
    assert task["status"] == "pending_review"
    with c.app.state.sessions() as db:
        engine = db.get_bind()
    sql = []

    def observe(conn, cursor, query, params, context, many):
        sql.append(query.lstrip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", observe)
    try:
        responses = [
            c.get(url, headers=auth(role)).raise_for_status() for role in (DEV, REVIEW, PEER)
        ]
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert set(sql) == {"SELECT"}
    assert all(
        r.headers["cache-control"] == "no-store" and "self.assertEqual" not in r.text
        for r in responses
    )
    result = responses[0].json()
    assert result == responses[1].json() == responses[2].json()
    candidate, patch = sandbox.validate_edits(SAMPLE_FILES, [EDIT])
    assert result == dict(
        task_id=tid,
        repo_id=repo["id"],
        revision=repo["revision"],
        patch_sha256=sha(patch),
        candidate_revision=digest(candidate),
        changed=[PRICING],
        unparsed=[],
        omitted=0,
        items=result["items"],
    )
    (item,) = result["items"]
    assert item["name"] == "quote" and item["path"] == PRICING
    assert item["before"]["line"] == item["after"]["line"] == 23
    assert item["before"]["signature"] == "quote(order)"
    assert item["after"]["signature"] == "quote(*, order)"
    assert calls(item) == [
        ("shop/checkout.py", 11, "incompatible"),
        ("tests/test_checkout.py", 19, "incompatible"),
    ]
    assert c.get(base, headers=auth(DEV)).json() == task
    c.post(
        base + "/review",
        headers=auth(REVIEW),
        json=dict(decision="reject", comment="需要兼容现有调用"),
    ).raise_for_status()
    assert c.get(url, headers=auth(DEV)).raise_for_status().json() == result


@pytest.mark.parametrize("damage", ["seal", "scope", "snapshot", "approval"])
def test_historical_bindings_checked_before_returning_callers(lab, damage):
    c, base, tid, repo = lab
    if damage == "approval":
        c.post(
            base + "/review",
            headers=auth(REVIEW),
            json=dict(decision="approve", comment="校验审批绑定"),
        ).raise_for_status()
    with c.app.state.sessions.begin() as db:
        if damage == "seal":
            db.get(EvidenceReceipt, tid).seal = "0" * 64
        elif damage == "scope":
            db.get(TaskScope, tid).digest = "f" * 64
        elif damage == "snapshot":
            db.get(Repo, repo["id"]).revision = "d" * 64
        else:
            task = db.get(Task, tid)
            task.review = dict(task.review, patch_sha256="0" * 64)
    result = c.get(base + "/call-impact", headers=auth(REVIEW))
    assert result.status_code == 409 and set(result.json()) == {"detail"}
    assert "shop/checkout.py" not in result.text
