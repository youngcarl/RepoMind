"""Dry-run contract, snapshot identity and all-or-nothing release gates."""

import io
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind import materialize, sandbox
from repomind.api import create_app
from repomind.config import Config
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.snapshots import digest
from repomind.store import Repo, Task, uid
from sqlalchemy import event

REVIEW = {"X-Demo-Role": "reviewer"}
DECISION = {"decision": "approve", "comment": "已检查差异"}
ROUTE = "/transplant/preview"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "sample.py"


def get(c, url):
    return c.get(url).raise_for_status().json()


def upload(c, files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        for path, text in files.items():
            z.writestr(path, text)
    return (
        c.post("/api/repos", files={"file": ("trial.zip", raw.getvalue())})
        .raise_for_status()
        .json()
    )


def bind(task, target):
    return dict(
        target_id=target["id"],
        target_revision=target["revision"],
        base_revision=digest(SAMPLE_FILES),
        patch_sha256=sha256(task["diff"].encode()).hexdigest(),
    )


@pytest.fixture
def demo(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Preview must not run tests or contact a provider")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(sandbox, "_docker_test", forbidden)
    cfg = Config(database=f"sqlite:///{tmp_path}/preview.db", embedded=False, verify_sample=False)
    with TestClient(create_app(cfg)) as c:
        task = get(c, "/api/tasks")[0]
        yield c, "/api/tasks/" + task["id"], task


@pytest.fixture
def reviewed(demo):
    c, path, task = demo
    c.post(path + "/review", json=DECISION, headers=REVIEW).raise_for_status()
    other = upload(c, {**SAMPLE_FILES, "extra.py": "# must stay private\n"})
    return c, path, bind(task, other)


def test_reproducible_target_and_read_only_preview(demo, tmp_path):
    c, path, task = demo

    def export(name, expected):
        dest = tmp_path / name
        r = subprocess.run(
            [sys.executable, "-I", "-S", "-X", "utf8", str(SCRIPT), "--drift", str(dest)],
            cwd=tmp_path,
            check=False,
            timeout=15,
            capture_output=True,
        )
        assert r.returncode == expected, r.stderr
        return dest

    data = export("偏移.zip", 0).read_bytes()
    assert export("other.zip", 0).read_bytes() == data
    assert export("偏移.zip", 1).read_bytes() == data
    assert not export("wrong.md", 1).exists()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        target = {p: z.read(p).decode() for p in z.namelist()}
    repo = c.post("/api/repos", files={"file": ("drift.zip", data)}).raise_for_status().json()
    assert digest(target) == repo["revision"]
    body = bind(task, repo)
    assert c.post(path + ROUTE, json=body).status_code == 409
    c.post(path + "/review", json=DECISION, headers=REVIEW).raise_for_status()
    checkpoint = [
        path,
        path + "/events",
        path + "/threads",
        path + "/snapshot",
        "/api/tasks",
        "/api/repos",
        "/api/quota",
    ]
    state = [get(c, u) for u in checkpoint]
    handoff = c.get(path + "/handoff").raise_for_status().content

    with c.app.state.sessions() as db:
        engine = db.get_bind()
    statements = []

    def sql(_conn, _cursor, stmt, *_):
        statements.append(stmt.lstrip().lower())

    event.listen(engine, "before_cursor_execute", sql)
    try:
        r = c.post(path + ROUTE, json=body, headers=REVIEW).raise_for_status()
        assert r.headers["cache-control"] == "no-store"
        result = r.json()
        assert c.post(path + ROUTE, json=body).json() == result
    finally:
        event.remove(engine, "before_cursor_execute", sql)
    assert statements and all(s.startswith("select") for s in statements)
    assert result["status"] == "ready" and result["reason"] is None
    assert {k: result[k] for k in body} == body
    assert [f["status"] for f in result["files"]] == ["relocated", "exact"]
    assert [(h["base_line"], h["target_line"]) for h in result["files"][0]["hunks"]] == [
        (3, 5),
        (16, 22),
    ]
    expected, delta = sandbox.validate_edits(target, SAMPLE_EDITS)
    assert result["diff"] == delta and delta != task["diff"]
    assert materialize.apply_patch(target, result["diff"]) == expected
    assert result["result_revision"] == digest(expected)
    assert "def has_discount" in expected["shop/pricing.py"]
    assert result["checks"][-1]["status"] == "skipped"
    assert [get(c, u) for u in checkpoint] == state
    assert c.get(path + "/handoff").content == handoff


@pytest.mark.parametrize("field", ["target_id", "target_revision", "base_revision", "patch_sha256"])
def test_missing_extra_mistyped_and_stale_ids(reviewed, field):
    c, path, body = reviewed
    for bad in (
        {k: v for k, v in body.items() if k != field},
        {**body, field: 3},
        {**body, field: "a" * 63},
        {**body, field: "A" * len(body[field])},
    ):
        assert c.post(path + ROUTE, json=bad).status_code == 422
    wrong = {**body, field: "0" * len(body[field])}
    assert c.post(path + ROUTE, json=wrong).status_code == (404 if field == "target_id" else 409)


@pytest.mark.parametrize("key", ["workspace", "diff", "files", "apply", "run_tests", "fuzz"])
def test_not_an_arbitrary_patch_or_execution_endpoint(reviewed, key):
    c, path, body = reviewed
    assert c.post(path + ROUTE, json={**body, key: True}).status_code == 422
    assert c.post(path + "/snapshot", json=body).status_code == 422


def test_refuse_self_and_unknown_source(reviewed):
    c, path, body = reviewed
    task = get(c, path)
    same = {**body, "target_id": task["repo_id"], "target_revision": body["base_revision"]}
    assert c.post(path + ROUTE, json=same).status_code == 422
    assert c.post("/api/tasks/" + uid() + ROUTE, json=body).status_code == 404


@pytest.mark.parametrize(
    "tamper",
    [
        "base",
        "target",
        "target_revision",
        "status",
        "patch",
        "approval",
        "actor",
        "decision",
        "checks",
        "missing_base",
        "noncanonical",
        "old_review",
        "legacy_no_bind",
    ],
)
def test_revalidate_each_evidence_before_matching(reviewed, tamper):
    c, path, body = reviewed
    with c.app.state.sessions.begin() as db:
        task = db.get(Task, path.split("/")[-1])
        target = db.get(Repo, body["target_id"])
        base = db.get(Repo, task.repo_id)
        if tamper == "base":
            base.files = {**base.files, "extra.py": "# corrupted"}
        elif tamper == "target":
            target.files = {**target.files, "extra.py": "# corrupted"}
        elif tamper == "target_revision":
            target.revision = "0" * 64
        elif tamper == "status":
            task.status = "rejected"
        elif tamper == "patch":
            task.diff += "junk"
        elif tamper == "approval":
            task.review = {**task.review, "patch_sha256": "0" * 64}
        elif tamper == "actor":
            task.review = {**task.review, "actor": task.requested_by}
        elif tamper == "decision":
            task.review = {**task.review, "decision": "reject"}
        elif tamper == "checks":
            task.checks = [{"status": "failed"}]
        elif tamper == "missing_base":
            task.review = {k: v for k, v in task.review.items() if k != "base_revision"}
        elif tamper == "noncanonical":
            task.diff = task.diff.replace(" from dataclasses import dataclass", " # tampered")
            body["patch_sha256"] = sha256(task.diff.encode()).hexdigest()
            task.review = {**task.review, "patch_sha256": body["patch_sha256"]}
        else:
            omit = {"handoff_version"}
            if tamper == "legacy_no_bind":
                omit.add("base_revision")
            task.review = {k: v for k, v in task.review.items() if k not in omit}
    r = c.post(path + ROUTE, json=body)
    assert r.status_code == (200 if tamper == "old_review" else 409)
    assert "must stay private" not in r.text
    if tamper == "old_review":
        assert r.json()["status"] == "ready"
    else:
        assert "diff" not in r.json()


@pytest.mark.parametrize("case", ["missing", "partial", "already_applied", "conflict", "blocked"])
def test_conflicts_and_mixed_files_never_leak_partial_patches(reviewed, case):
    c, path, _ = reviewed
    task = get(c, path)
    approved, _ = sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    key = "shop/pricing.py"
    target = dict(SAMPLE_FILES)
    if case == "missing":
        del target[key]
    elif case == "partial":
        target[key] = approved[key]
    elif case == "already_applied":
        target = approved
    elif case == "conflict":
        target[key] = target[key].replace("return 0", "return 1")
    else:
        target[key] = "oops = )\n" + target[key]
    data = bind(task, upload(c, target))
    r = c.post(path + ROUTE, json=data).raise_for_status().json()
    if case == "partial":
        assert r["status"] == "ready" and r["result_revision"] == digest(approved)
        assert sandbox.changed_paths(r["diff"]) == ["tests/test_checkout.py"]
    else:
        assert r["status"] == ("conflict" if case == "missing" else case)
        assert r["reason"] and r["diff"] == "" and r["result_revision"] is None
        assert any(c["status"] == "failed" for c in r["checks"]) == (case == "blocked")
