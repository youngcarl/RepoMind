"""Regression tests for AST-based test preservation advice and its signed-task boundary."""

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
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt, Task, TaskScope
from repomind.worker import work_once
from sqlalchemy import event

REFUND = "tests/test_refunds.py"
CHECK = "self.assertEqual(amount, 23_000)"
METHOD = "def test_only_refund_paid_amount(self):"
QUALIFIED = "RefundTests.test_only_refund_paid_amount"
BLOCK = (
    f"    {METHOD}\n"
    + '        amount = refund_amount(self.order, Receipt("R-01", 23_000))\n        '
    + CHECK
)
DEV, PEER, REVIEWER, OUTSIDE = (c * 32 for c in "abrx")
TEAM = {
    DEV: Principal("alpha", "Alex", "developer"),
    PEER: Principal("alpha", "Ben", "developer"),
    REVIEWER: Principal("alpha", "Casey", "reviewer"),
    OUTSIDE: Principal("beta", "Alex", "developer"),
}


def sha(text):
    return sha256(text.encode()).hexdigest()


def project(before, after, patch=None):
    from repomind.test_changes import analyze

    proposal = Proposal(
        "task-id",
        "repo-id",
        digest(before),
        sha(patch or sandbox._patch(before, after)[1]),
        before,
        after,
    )
    base, candidate = before.copy(), after.copy()
    report = analyze(proposal)
    assert before == base and after == candidate
    assert report == dict(
        task_id=proposal.task_id,
        repo_id=proposal.repo_id,
        revision=digest(base),
        candidate_revision=digest(candidate),
        patch_sha256=proposal.patch_sha256,
        changed=sorted(p for p in before if base[p] != candidate[p]),
        unparsed=report["unparsed"],
        omitted=report["omitted"],
        items=report["items"],
    )
    for item in report["items"]:
        assert set(item) == {"path", "name", "before", "after", "signals"}
        assert len(item["signals"]) == len(set(item["signals"]))
        for side in ("before", "after"):
            if (span := item[side]) is not None:
                assert set(span) == {"start", "end", "assertions"}
                assert all(type(v) is int for v in span.values())
                assert span["assertions"] >= 0 and 1 <= span["start"] <= span["end"]
    return report


@pytest.mark.parametrize(
    "anchor,replacement,signal,assertions",
    [
        (CHECK, "pass", "fewer_assertions", 0),
        (CHECK, "self.assertTrue(True)", "trivial_added", 1),
        (CHECK, "self.assertEqual(amount, amount)", "trivial_added", 1),
        (METHOD, '@unittest.skip("later")\n    ' + METHOD, "skip_added", 1),
        (CHECK, 'self.skipTest("later")', "skip_added", 0),
        (CHECK, "return\n        " + CHECK, "unreachable_added", 1),
        (METHOD, "def test_new_name(self):", "removed", None),
        (BLOCK, "", "removed", None),
        (CHECK, "self.assertEqual( amount , 23000 )", "unchanged", 1),
        (CHECK, CHECK + "\n        self.assertGreater(amount, 0)", None, 2),
        (CHECK, "assert amount == 23_000", None, 1),
    ],
    ids=[
        "elide",
        "constant",
        "same-operands",
        "decorator",
        "skip-call",
        "early-return",
        "rename",
        "delete",
        "format-only",
        "increase",
        "assert-switch",
    ],
)
def test_refund_preservation_cases(anchor, replacement, signal, assertions):
    updated, patch = sandbox.validate_edits(
        SAMPLE_FILES, [dict(path=REFUND, before=anchor, after=replacement)]
    )
    result = project(SAMPLE_FILES, updated, patch)
    assert not result["omitted"] and result["unparsed"] == []
    assert result["changed"] == [REFUND]
    if signal == "unchanged":
        assert result["items"] == []
        return
    rows = {item["name"]: item for item in result["items"]}
    row = rows[QUALIFIED]
    assert row["path"] == REFUND
    assert row["before"]["assertions"] == 1
    assert row["before"]["end"] - row["before"]["start"] == 2
    if assertions is None:
        assert row["after"] is None
    else:
        assert row["after"]["assertions"] == assertions
    if signal:
        assert signal in row["signals"]
    else:
        assert row["signals"] == []
    if replacement.startswith("def test_new_name"):
        added = rows["RefundTests.test_new_name"]
        assert added["before"] is None and not added["signals"]
    assert "receipt mismatch" not in str(result) and "23_000" not in str(result)


def test_module_and_direct_methods_only_even_in_production_no_execution():
    path = "pricing.py"
    text = (
        "raise RuntimeError('MUST_NOT_EXECUTE')\n"
        "def helper():\n    def test_hidden():\n        assert value\n"
        "async def testAsync():\n    assert await read_total()\n"
        "class Sales:\n    def test_amount(self):\n        self.assertEqual(price(), 12)\n"
        "class Other:\n    def test_amount(self):\n        def inner():\n            assert value\n"
        "        return inner\n"
    )
    result = project({path: ""}, {path: text})
    rows = {item["name"]: item for item in result["items"]}
    assert set(rows) == {"testAsync", "Sales.test_amount", "Other.test_amount"}
    assert rows["testAsync"]["after"] == dict(start=5, end=6, assertions=1)
    assert rows["Sales.test_amount"]["after"] == dict(start=8, end=9, assertions=1)
    empty = rows["Other.test_amount"]
    assert empty["after"] == dict(start=11, end=14, assertions=0)
    assert "empty_added" in empty["signals"]
    assert "MUST_NOT_EXECUTE" not in str(result)


def test_changing_duplicate_definition_is_one_ambiguous_item():
    a = "def test_repeat():\n    assert first()\n"
    b = "def test_repeat():\n    assert second()\n"
    result = project({"main.py": a + b}, {"main.py": a + b.replace("second", "third")})
    (row,) = result["items"]
    assert row["name"] == "test_repeat" and "ambiguous" in row["signals"]
    assert row["before"] == row["after"] == dict(start=1, end=4, assertions=2)


def test_existing_weakness_not_reclassified_as_new():
    source = '@unittest.skip("later")\ndef test_price():\n    assert True\n    assert price()==3\n'
    (item,) = project({"x.py": source}, {"x.py": source.replace("==3", "==4")})["items"]
    assert item["signals"] == []


def test_unparsed_either_side_not_reported_as_wholesale_removal():
    good = "def test_rate():\n    assert rate()\n"
    bad = "def test_rate(:\n"
    base = {"before.py": bad, "after.py": good, "README.md": good, "stable.py": bad}
    target = {**base, "before.py": good, "after.py": bad, "README.md": bad}
    result = project(base, target)
    assert result["unparsed"] == ["after.py", "before.py"] and not result["items"]
    assert result["changed"] == ["README.md", "after.py", "before.py"]


def test_global_cap_keeps_signals_even_in_lexically_last_file():
    additions = "".join(f"def test_item_{i:03d}():\n    assert actual()=={i}\n" for i in range(87))
    before = {"a.py": "", "z.py": "def test_weak():\n    assert total()\n"}
    after = {"a.py": additions, "z.py": "def test_weak():\n    pass\n"}
    result = project(before, after)
    assert result == project(dict(reversed(before.items())), dict(reversed(after.items())))
    assert result["omitted"] == 8 and len(result["items"]) == 80
    first, *rest = result["items"]
    assert first["path"] == "z.py" and "fewer_assertions" in first["signals"]
    assert all(not row["signals"] for row in rest)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


def test_demo_report_matches_actual_checkout_patch(tmp_path):
    config = Config(database=f"sqlite:///{tmp_path}/demo.db", embedded=False)
    with TestClient(create_app(config)) as c:
        task = c.get("/api/tasks").raise_for_status().json()[0]
        url = f"/api/tasks/{task['id']}/test-changes"
        result = c.get(url).raise_for_status().json()
        assert result == c.get(url, headers={"X-Demo-Role": "reviewer"}).raise_for_status().json()
        updated, patch = sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
        expected = project(SAMPLE_FILES, updated, patch)
        assert result == dict(expected, task_id=task["id"], repo_id=task["repo_id"])
        assert result["changed"] == ["shop/pricing.py", "tests/test_checkout.py"]
        assert {row["name"] for row in result["items"]} == {
            "CheckoutTests.test_one_cent_below_threshold",
            "CheckoutTests.test_exact_threshold",
            "CheckoutTests.test_discount_applies_only_once",
            "CheckoutTests.test_refunded_order_has_no_discount",
        }
        for row in result["items"]:
            assert row["before"] is None and row["after"]["assertions"] == 1 and not row["signals"]


def auth(who):
    return {"Authorization": "Bearer " + who}


@pytest.fixture
def lab(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/team.db",
        embedded=False,
        demo=False,
        keys=TEAM,
        provider="openai",
        model="fixture",
        base_url="https://fixture.invalid",
    )
    with TestClient(create_app(cfg)) as c:
        path = "tests/test_fee.py"
        stream = BytesIO()
        with ZipFile(stream, "w") as z:
            z.writestr(
                path,
                'from fees import fee\n\ndef test_fee():\n    assert fee() == 7, "PRIVATE_TEST_NOTE"\n',
            )
            z.writestr("fees.py", "def fee():\n    return 7\n")
        repo = (
            c.post("/api/repos", files={"file": ("fee.zip", stream.getvalue())}, headers=auth(DEV))
            .raise_for_status()
            .json()
        )
        request = dict(repo_id=repo["id"], prompt="调整 tests/test_fee.py 的 test_fee 断言。")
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
                headers={**auth(DEV), "Idempotency-Key": "test-preserve-001"},
            )
            .raise_for_status()
            .json()
        )
        base = f"/api/tasks/{task['id']}"
        assert c.get(base + "/test-changes", headers=auth(DEV)).status_code == 409
        answers = [
            dict(paths=[path], plan=["查看断言"]),
            dict(summary="修改断言", edits=[dict(path=path, before="fee() == 7", after="True")]),
        ]

        def respond(request):
            assert request.url.host == "fixture.invalid"
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": json.dumps(answers.pop(0))},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )

        sessions = c.app.state.sessions
        assert work_once(
            replace(cfg, key="fixture-worker", keys={}), sessions, httpx.MockTransport(respond)
        )
        assert not answers
        yield c, base, task["id"]


def test_workspace_only_advisory_no_side_effects(lab):
    c, base, _ = lab
    url = base + "/test-changes"
    assert c.get(url).status_code == 401
    assert c.get(url, headers=auth(OUTSIDE)).status_code == 404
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
            c.get(url, headers=auth(role)).raise_for_status() for role in (DEV, PEER, REVIEWER)
        ]
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert set(sql) == {"SELECT"}
    assert all(
        r.headers["cache-control"] == "no-store" and "PRIVATE_TEST_NOTE" not in r.text
        for r in responses
    )
    first, second, third = (r.json() for r in responses)
    assert first == second == third and first["patch_sha256"] == sha(task["diff"])
    (row,) = first["items"]
    assert row["name"] == "test_fee" and "trivial_added" in row["signals"]
    assert c.get(base, headers=auth(DEV)).json() == task
    c.post(
        base + "/review",
        headers=auth(REVIEWER),
        json=dict(decision="reject", comment="需保留业务断言"),
    ).raise_for_status()
    assert c.get(url, headers=auth(PEER)).raise_for_status().json() == first


@pytest.mark.parametrize("damage", ["seal", "scope", "approval"])
def test_corrupt_replay_cannot_disclose_a_report(lab, damage):
    c, base, tid = lab
    if damage == "approval":
        c.post(
            base + "/review",
            headers=auth(REVIEWER),
            json=dict(decision="approve", comment="核对绑定"),
        ).raise_for_status()
    with c.app.state.sessions.begin() as db:
        if damage == "seal":
            db.get(EvidenceReceipt, tid).seal = "0" * 64
        elif damage == "scope":
            db.get(TaskScope, tid).digest = "0" * 64
        else:
            task = db.get(Task, tid)
            task.review = dict(task.review, patch_sha256="0" * 64)
    result = c.get(base + "/test-changes", headers=auth(REVIEWER))
    assert result.status_code == 409 and set(result.json()) == {"detail"}
    assert "PRIVATE_TEST_NOTE" not in result.text
