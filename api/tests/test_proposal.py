"""Read-only proposal dependency analysis: immutable base, authorized edits, local full graph."""

import json
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import evidence, sandbox
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt, Repo, RouteBinding, Task, TaskPins, TaskScope
from repomind.worker import work_once
from sqlalchemy import event

DEV, PEER, REVIEWER, OTHER = (c * 32 for c in "abcx")
TEAM = {
    DEV: Principal("local", "Alex", "developer"),
    PEER: Principal("local", "Ben", "developer"),
    REVIEWER: Principal("local", "Casey", "reviewer"),
    OTHER: Principal("other", "Alex", "developer"),
}
ORDER = "orders.py"
LEGACY = "legacy.py"
EXCLUDED = "warehouse.py"
CREDITS = "credits.py"
FILES = {
    ORDER: "import legacy\n\ndef order_count():\n    return 3\n",
    LEGACY: "import orders\n\nold_limit = 1\n",
    EXCLUDED: "import orders\n\nlocal_marker = 'PRIVATE_NOT_TRANSMITTED'\n",
    CREDITS: "def credit_limit():\n    return 10\n",
}
EDITS = [
    dict(path=ORDER, before="import legacy", after="import warehouse"),
    dict(path=CREDITS, before="return 10", after="return 20"),
]
CANDIDATE = {
    **FILES,
    ORDER: FILES[ORDER].replace("legacy", "warehouse"),
    CREDITS: FILES[CREDITS].replace("10", "20"),
}
EMPTY = dict(edge_count=0, edges=[], pair_count=0, group_count=0, cycles=[])


def auth(who):
    return {"Authorization": "Bearer " + who}


def sha(patch):
    return sha256(patch.encode()).hexdigest()


def delta(target):
    return dict(
        edge_count=1,
        edges=[dict(source=ORDER, target=target)],
        pair_count=1,
        group_count=1,
        cycles=[dict(loop=[ORDER, target, ORDER], size=2, pairs=1)],
    )


@dataclass
class Lab:
    client: TestClient
    config: Config
    repo: dict
    tid: str

    @property
    def url(self):
        return "/api/tasks/" + self.tid

    def get(self, path, who=DEV):
        return self.client.get(path, headers=auth(who)).raise_for_status().json()

    def query(self, who=REVIEWER):
        return self.client.get(self.url + "/dependencies", headers=auth(who))

    def review(self, decision):
        return (
            self.client.post(
                self.url + "/review",
                json=dict(decision=decision, comment="已核对独立评审材料"),
                headers=auth(REVIEWER),
            )
            .raise_for_status()
            .json()
        )

    def execute(self, broken=False):
        traffic = []

        def replay(request):
            payload = json.loads(json.loads(request.content)["messages"][-1]["content"])
            traffic.append(payload)
            if len(traffic) == 1:
                answer = dict(paths=[ORDER, CREDITS], plan=["切换订单来源", "更新信用上限"])
            else:
                answer = dict(
                    summary="更新订单来源和额度",
                    edits=[dict(EDITS[0], after=")")] if broken else EDITS,
                )
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(answer)}}]}
            )

        assert work_once(
            replace(self.config, keys={}, key="fixture-worker"),
            self.client.app.state.sessions,
            httpx.MockTransport(replay),
        )
        assert len(traffic) == (3 if broken else 2)
        assert "PRIVATE_NOT_TRANSMITTED" not in str(traffic)
        assert EXCLUDED not in str(traffic)
        assert traffic[1]["sources"] == {p: FILES[p] for p in (ORDER, CREDITS)}
        return self.get(self.url)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *_: pytest.fail("network"))


@pytest.fixture
def lab(tmp_path):
    config = Config(
        database=f"sqlite:///{tmp_path}/tasks.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider="openai",
        base_url="https://fixture.invalid",
        model="fixture-model",
    )
    with TestClient(create_app(config)) as c:
        stream = BytesIO()
        with ZipFile(stream, "w") as z:
            for path, text in FILES.items():
                z.writestr(path, text)
        repo = (
            c.post(
                "/api/repos", files={"file": ("modules.zip", stream.getvalue())}, headers=auth(DEV)
            )
            .raise_for_status()
            .json()
        )
        query = dict(
            repo_id=repo["id"],
            prompt="调整 orders.py 与 credits.py 的数据来源和信用上限。",
            excluded_paths=[EXCLUDED],
            pinned_paths=[CREDITS],
        )
        preview = (
            c.post("/api/context/preview", json=query, headers=auth(DEV)).raise_for_status().json()
        )
        assert EXCLUDED not in preview["inventory"]
        body = dict(query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
        task = (
            c.post(
                "/api/tasks",
                json=body,
                headers={**auth(DEV), "Idempotency-Key": "proposal-fixture"},
            )
            .raise_for_status()
            .json()
        )
        yield Lab(c, config, repo, task["id"])


@pytest.fixture
def ready(lab):
    assert lab.execute()["status"] == "pending_review"
    return lab


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_remote_local_graph_not_limited_to_sent_files_or_cached_index(ready, decision):
    lab = ready
    sessions = lab.client.app.state.sessions
    task = lab.get(lab.url)
    events = lab.get(lab.url + "/events")
    assert lab.client.get(lab.url + "/dependencies").status_code == 401
    assert lab.query(OTHER).status_code == 404
    with sessions.begin() as db:
        # Deliberately unusable cache. Both graph sides must derive from source.
        row = db.get(Repo, lab.repo["id"])
        original_graph = row.graph
        row.graph = {"edges": [{"source": "unknown.py", "target": "ghost.py"}]}
        engine = db.get_bind()
    statements = []

    def watch(conn, cursor, sql, params, context, many):
        statements.append(sql.lower())

    event.listen(engine, "before_cursor_execute", watch)
    try:
        response = lab.query().raise_for_status()
        report = response.json()
        assert (
            report
            == lab.query(DEV).raise_for_status().json()
            == lab.query(PEER).raise_for_status().json()
        )
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert statements and all(
        sql.lstrip().startswith("select") and "repositories.graph" not in sql for sql in statements
    )
    assert response.headers["cache-control"] == "no-store"
    assert all(
        s not in response.text
        for s in (
            "PRIVATE_NOT_TRANSMITTED",
            "fixture.invalid",
            "fixture-worker",
            "import ",
            "credit_limit",
            DEV,
        )
    )
    assert report == dict(
        task_id=lab.tid,
        repo_id=lab.repo["id"],
        revision=digest(FILES),
        patch_sha256=sha(task["diff"]),
        candidate_revision=digest(CANDIDATE),
        changed=[CREDITS, ORDER],
        added=delta(EXCLUDED),
        removed=delta(LEGACY),
    )
    assert lab.get(lab.url) == task and lab.get(lab.url + "/events") == events
    assert lab.get(lab.url + "/snapshot") == {"repo": None, "derivation": None}
    # Impact and approval rely on the cached graph and must explicitly refuse bad data.
    repo_impact = f"/api/repos/{lab.repo['id']}/impact?path={ORDER}"
    for path in (lab.url + "/impact", repo_impact):
        assert lab.client.get(path, headers=auth(REVIEWER)).status_code == 409
    blocked = lab.client.post(
        lab.url + "/review",
        json=dict(decision="approve", comment="审批应被损坏的索引阻止"),
        headers=auth(REVIEWER),
    )
    assert blocked.status_code == 409
    assert lab.get(lab.url) == task and lab.get(lab.url + "/events") == events
    with sessions.begin() as db:
        db.get(Repo, lab.repo["id"]).graph = original_graph
    for path in (lab.url + "/impact", repo_impact):
        assert lab.client.get(path, headers=auth(REVIEWER)).status_code == 200
    reviewed = lab.review(decision)
    assert reviewed["status"] == ("approved" if decision == "approve" else "rejected")
    assert lab.query().raise_for_status().json() == report
    assert lab.get("/api/quota")["used"] == 2
    with sessions() as db:
        assert db.get(Repo, lab.repo["id"]).files == FILES


def test_no_analysis_while_queued_or_after_failed_repair_even_with_bound_patch(lab):
    assert lab.query().status_code == 409
    task = lab.execute(broken=True)
    assert task["status"] == "failed" and task["diff"]
    with lab.client.app.state.sessions() as db:
        assert db.get(EvidenceReceipt, lab.tid).patch_sha256 == sha(task["diff"])
    assert lab.query().status_code == 409


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "seal",
        "patch_hash",
        "empty_patch",
        "snapshot",
        "route",
        "scope",
        "pin",
        "excluded_edit",
        "wrong_anchor",
        "running",
        "cancelled",
    ],
)
def test_damaged_proposals_fail_closed_even_when_patch_is_resealed(ready, damage):
    lab = ready
    assert lab.query().status_code == 200
    with lab.client.app.state.sessions.begin() as db:
        task = db.get(Task, lab.tid)
        receipt = db.get(EvidenceReceipt, lab.tid)
        if damage == "missing":
            db.delete(receipt)
        elif damage == "seal":
            receipt.seal = "0" * 64
        elif damage == "patch_hash":
            receipt.patch_sha256 = "1" * 64
            receipt.seal = evidence.checksum(task, receipt)
        elif damage == "snapshot":
            repo = db.get(Repo, task.repo_id)
            repo.files = {**repo.files, EXCLUDED: "private = 'CHANGED_PRIVATE_VALUE'\n"}
        elif damage == "route":
            db.delete(db.get(RouteBinding, lab.tid))
        elif damage == "scope":
            db.get(TaskScope, lab.tid).excluded_paths = []
        elif damage == "pin":
            db.delete(db.get(TaskPins, lab.tid))
        elif damage in ("running", "cancelled"):
            task.status = damage
        else:
            if damage == "excluded_edit":
                edit = dict(path=EXCLUDED, before="import orders", after="import credits")
                task.diff = sandbox.validate_edits(FILES, [edit])[1]
            elif damage == "wrong_anchor":
                assert "-import legacy" in task.diff
                task.diff = task.diff.replace("-import legacy", "-import unknown")
            else:
                task.diff = ""
            receipt.patch_sha256 = sha(task.diff)
            receipt.seal = evidence.checksum(task, receipt)
    result = lab.query()
    assert result.status_code == 409 and set(result.json()) == {"detail"}
    assert all(
        value not in result.text
        for value in (
            "PRIVATE_NOT_TRANSMITTED",
            "CHANGED_PRIVATE_VALUE",
            EXCLUDED,
            "import unknown",
        )
    )
    assert lab.query(OTHER).status_code == 404


@pytest.mark.parametrize("field", ["missing", "base_revision", "patch_sha256", "actor", "decision"])
def test_approval_binding_is_required_after_transition(ready, field):
    lab = ready
    assert lab.review("approve")["status"] == "approved"
    with lab.client.app.state.sessions.begin() as db:
        task = db.get(Task, lab.tid)
        if field == "missing":
            task.review = None
        else:
            new = {"actor": task.requested_by, "decision": "reject"}.get(field, "0" * 64)
            task.review = {**task.review, field: new}
    assert lab.query().status_code == 409


def test_demo_seed_has_no_dependency_changes_and_cannot_be_substituted(tmp_path):
    cfg = Config(database=f"sqlite:///{tmp_path}/sample.db", embedded=False)
    with TestClient(create_app(cfg)) as c:
        task = c.get("/api/tasks").raise_for_status().json()[0]
        base = "/api/tasks/" + task["id"]
        url = base + "/dependencies"
        candidate, patch = sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
        report = c.get(url).raise_for_status().json()
        assert report == dict(
            task_id=task["id"],
            repo_id=task["repo_id"],
            revision=digest(SAMPLE_FILES),
            patch_sha256=sha(patch),
            candidate_revision=digest(candidate),
            changed=["shop/pricing.py", "tests/test_checkout.py"],
            added=EMPTY,
            removed=EMPTY,
        )
        assert c.get(url, headers={"X-Demo-Role": "reviewer"}).raise_for_status().json() == report
        with c.app.state.sessions.begin() as db:
            repo = db.get(Repo, task["repo_id"])
            repo.sample = False
        assert c.get(url).status_code == 409
