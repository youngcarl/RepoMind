"""Pinned evidence is an author-confirmed part of a task, not an editable-file whitelist."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, replace
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.indexer import build_index
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT
from repomind.snapshots import digest
from repomind.store import Derivation, Repo, TaskPins, TaskScope, uid
from repomind.worker import work_once

AUTHOR, PEER, REVIEWER, OTHER = ("a" * 32, "p" * 32, "r" * 32, "z" * 32)
PREVIEW = "/api/context/preview"
TASKS = "/api/tasks"
PINS = ["policy/cap.py", "tests/test_cap.py"]
HIDDEN = "archive/unused.py"
TARGET = "inventory.py"
FILES = {
    TARGET: "def remaining(stock, held):\n    return stock - held\n",
    "checkout.py": "from inventory import remaining\navailable = remaining(1, 2)\n",
    PINS[0]: "def cap(number):\n    return max(0, number)\n",
    PINS[1]: "from policy.cap import cap\ndef test_cap():\n    assert cap(-1) == 0\n",
    HIDDEN: 'note = "OMITTED_FIXTURE_ONLY"\n',
}
PROMPT = "修正 inventory.remaining 的库存扣减逻辑，预留超过库存时返回零。"
CONFIRM = {"confirm_remote": True}


def auth(token=AUTHOR, key=None):
    headers = {"Authorization": "Bearer " + token}
    if key:
        headers["Idempotency-Key"] = "pins-" + key
    return headers


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@dataclass
class Lab:
    client: TestClient
    cfg: Config
    repo: dict

    @property
    def sessions(self):
        return self.client.app.state.sessions

    @property
    def query(self):
        return {"repo_id": self.repo["id"], "prompt": PROMPT, "excluded_paths": [HIDDEN]}

    def preview(self, pins=PINS, actor=AUTHOR):
        query = dict(self.query)
        if pins is not None:
            query["pinned_paths"] = pins
        return ok(self.client.post(PREVIEW, headers=auth(actor), json=query))

    def body(self, preview):
        data = dict(self.query, mode="remote", context_digest=preview["digest"], **CONFIRM)
        if "pinned_paths" in preview:
            data["pinned_paths"] = preview["pinned_paths"]
        return data

    def submit(self, preview, key="pinned-task", **changes):
        data = {**self.body(preview), **changes}
        task = ok(self.client.post(TASKS, headers=auth(key=key), json=data), 202)
        assert task["context_digest"] == preview["digest"]
        return task["id"]

    def assert_receipt(self, tid, preview):
        for actor in (AUTHOR, PEER, REVIEWER):
            response = self.client.get(f"{TASKS}/{tid}/context", headers=auth(actor))
            assert ok(response) == preview
        with self.sessions() as db:
            receipt = db.get(TaskScope, tid)
            assert receipt.digest == preview["digest"] and receipt.excluded_paths == [HIDDEN]
            row = db.get(TaskPins, tid)
            if "pinned_paths" in preview:
                assert row.pinned_paths == preview["pinned_paths"]
            else:
                assert row is None

    def complete(self, tid):
        # The selected change is deliberately to an unpinned candidate. The mock only
        # drives the normal worker to pending_review, never an external model.
        replies = iter(
            [
                {"paths": [TARGET], "plan": ["核对扣减公式", "补充零下限"]},
                {
                    "summary": "限制库存下限",
                    "edits": [
                        {
                            "path": TARGET,
                            "before": "return stock - held",
                            "after": "return max(0, stock - held)",
                        }
                    ],
                },
            ]
        )

        def answer(request):
            message = {"content": json.dumps(next(replies))}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        worker = replace(self.cfg, keys={}, key="fixture-only")
        assert work_once(worker, self.sessions, httpx.MockTransport(answer))
        task = ok(self.client.get(f"{TASKS}/{tid}", headers=auth()))
        assert task["status"] == "pending_review", task["error"]
        return sha256(task["diff"].encode()).hexdigest()

    def approve(self, tid, checksum):
        return self.client.post(
            f"{TASKS}/{tid}/review",
            headers=auth(REVIEWER),
            json={"decision": "approve", "comment": "核对库存下限", "patch_sha256": checksum},
        )


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("network transport reached during pinned workflow test")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    cfg = Config(
        database=f"sqlite:///{tmp_path}/pinned.db",
        demo=False,
        embedded=False,
        provider="openai",
        model="fixture-model",
        base_url="https://fixture.invalid/v1",
        keys={
            AUTHOR: Principal("alpha", "Alice", "developer"),
            PEER: Principal("alpha", "Bob", "developer"),
            REVIEWER: Principal("alpha", "Cora", "reviewer"),
            OTHER: Principal("beta", "Alice", "developer"),
        },
    )
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for path, text in FILES.items():
            z.writestr("synthetic/" + path, text)
    with TestClient(create_app(cfg)) as client:
        response = client.post(
            "/api/repos", headers=auth(), files={"file": ("fixture.zip", archive.getvalue())}
        )
        yield Lab(client, cfg, ok(response, 201))


def test_sorted_pins_bind_preview_storage_and_idempotency(lab):
    preview = lab.preview(PINS[::-1])
    assert preview == lab.preview()
    assert preview["pinned_paths"] == preview["inventory"][:2] == PINS
    assert [row["path"] for row in preview["evidence"][:2]] == PINS
    assert TARGET in preview["inventory"] and HIDDEN not in preview["inventory"]
    assert "OMITTED_FIXTURE_ONLY" not in str(preview)
    alternate, plain = lab.preview(PINS[:1]), lab.preview(None)
    assert len({p["digest"] for p in (preview, alternate, plain)}) == 3
    assert plain == lab.preview([]) and "pinned_paths" not in plain
    tid = lab.submit(preview, pinned_paths=PINS[::-1])
    assert lab.submit(preview) == tid
    for stale in (alternate, plain):
        response = lab.client.post(TASKS, headers=auth(key="pinned-task"), json=lab.body(stale))
        assert response.status_code == 409
    assert [t["id"] for t in ok(lab.client.get(TASKS, headers=auth()))] == [tid]
    lab.assert_receipt(tid, preview)
    unpinned = lab.submit(plain, "plain-task", pinned_paths=[])
    assert lab.submit(plain, "plain-task") == unpinned
    lab.assert_receipt(unpinned, plain)


@pytest.mark.parametrize(
    "pins",
    [
        [HIDDEN],
        [PINS[0], PINS[0]],
        [*PINS, TARGET],
        ["missing.py"],
        ["Policy/cap.py"],
        ["./inventory.py"],
        [""],
        [None],
        None,
        TARGET,
    ],
)
def test_invalid_pins_never_reach_the_queue(lab, pins):
    query = dict(lab.query, pinned_paths=pins)
    assert lab.client.post(PREVIEW, headers=auth(), json=query).status_code == 422
    body = dict(query, mode="remote", context_digest="a" * 64, **CONFIRM)
    assert lab.client.post(TASKS, headers=auth(key="invalid-pins"), json=body).status_code == 422
    assert ok(lab.client.get(TASKS, headers=auth())) == []


def test_demo_rejects_even_empty_pins_on_an_otherwise_valid_sample(lab):
    rid = uid()
    with lab.sessions.begin() as db:
        db.add(
            Repo(
                id=rid,
                workspace="alpha",
                name="sample",
                sample=True,
                revision=digest(SAMPLE_FILES),
                files=SAMPLE_FILES,
                graph=build_index(SAMPLE_FILES),
            )
        )
    valid = {"repo_id": rid, "prompt": SAMPLE_PROMPT, "mode": "demo"}
    for paths in ([], ["shop/pricing.py"]):
        data = dict(valid, pinned_paths=paths)
        assert lab.client.post(TASKS, headers=auth(key="demo-pins"), json=data).status_code == 422
    ok(lab.client.post(TASKS, headers=auth(key="demo-pins"), json=valid), 202)


def test_pins_require_explicit_confirmation_and_cannot_cross_actors(lab):
    client = lab.client
    query = dict(lab.query, pinned_paths=PINS)
    preview = lab.preview()
    body = lab.body(preview)
    assert client.post(PREVIEW, json=query).status_code == 401
    for actor, status in ((REVIEWER, 403), (OTHER, 404)):
        assert client.post(PREVIEW, headers=auth(actor), json=query).status_code == status
        assert client.post(TASKS, headers=auth(actor, "denied"), json=body).status_code == status
    assert lab.preview(actor=PEER)["digest"] != preview["digest"]
    assert client.post(TASKS, headers=auth(PEER, "copied"), json=body).status_code == 409
    for key, status in (("pinned_paths", 409), ("context_digest", 422), ("confirm_remote", 422)):
        missing = {k: v for k, v in body.items() if k != key}
        assert client.post(TASKS, headers=auth(key="missing"), json=missing).status_code == status
    for pins in ([], PINS[:1], [TARGET]):
        other = dict(body, pinned_paths=pins)
        assert client.post(TASKS, headers=auth(key="different"), json=other).status_code == 409
    assert ok(client.get(TASKS, headers=auth())) == []
    tid = lab.submit(preview)
    history = f"{TASKS}/{tid}/context"
    assert client.get(history).status_code == 401
    hidden = client.get(history, headers=auth(OTHER))
    assert (
        hidden.status_code == 404
        and PINS[0] not in hidden.text
        and preview["digest"] not in hidden.text
    )
    lab.assert_receipt(tid, preview)


def test_retry_copies_authorized_pins_not_overrides_or_a_live_parent_reference(lab):
    preview = lab.preview(PINS[:1])
    tid = lab.submit(preview)
    url = f"{TASKS}/{tid}"
    ok(lab.client.post(url + "/cancel", headers=auth()))
    retry = url + "/retry"
    for actor, status in ((PEER, 403), (REVIEWER, 403), (OTHER, 404)):
        assert (
            lab.client.post(retry, headers=auth(actor, "retry-pins"), json=CONFIRM).status_code
            == status
        )
    headers = auth(key="retry-pins")
    for invalid in ({}, dict(CONFIRM, pinned_paths=[]), dict(CONFIRM, pinned_paths=PINS)):
        assert lab.client.post(retry, headers=headers, json=invalid).status_code == 422
    child = ok(lab.client.post(retry, headers=headers, json=CONFIRM), 202)
    assert child["retry_of"] == tid and child["context_digest"] == preview["digest"]
    assert ok(lab.client.post(retry, headers=headers, json=CONFIRM), 202)["id"] == child["id"]
    lab.assert_receipt(tid, preview)
    lab.assert_receipt(child["id"], preview)
    with lab.sessions.begin() as db:
        db.delete(db.get(TaskPins, tid))
    assert lab.client.get(url + "/context", headers=auth()).status_code == 409
    lab.assert_receipt(child["id"], preview)
    checksum = lab.complete(child["id"])
    assert ok(lab.approve(child["id"], checksum))["context_digest"] == preview["digest"]


@pytest.mark.parametrize("pins", [None, PINS], ids=["legacy-unpinned", "pinned"])
def test_history_approval_zip_and_derivation_preserve_the_same_receipt(lab, pins):
    preview = lab.preview(pins)
    tid = lab.submit(preview)
    url = f"{TASKS}/{tid}"
    checksum = lab.complete(tid)
    reviewed = ok(lab.approve(tid, checksum))
    assert reviewed["review"]["patch_sha256"] == checksum
    assert reviewed["context_digest"] == preview["digest"]
    lab.assert_receipt(tid, preview)
    bundle = lab.client.get(url + "/handoff", headers=auth()).raise_for_status().content
    with zipfile.ZipFile(io.BytesIO(bundle)) as z:
        receipt = json.loads(z.read("verification.json"))["context"]
        assert receipt == {
            k: preview[k]
            for k in (
                "digest",
                "revision",
                "provider",
                "model",
                "file_count",
                "excluded_paths",
                "inventory",
                "limits",
                "pinned_paths",
            )
            if k in preview
        }
        assert sha256(z.read("change.patch")).hexdigest() == checksum
        assert preview["digest"] in z.read("PR.md").decode()
    confirmation = {"patch_sha256": checksum, "base_revision": preview["revision"]}
    response = lab.client.post(url + "/snapshot", headers=auth(), json=confirmation)
    head = ok(response, 201)
    assert head["derivation"]["changed_paths"] == [TARGET]
    with lab.sessions() as db:
        files = db.get(Repo, head["repo"]["id"]).files
        assert "max(0, stock - held)" in files[TARGET]
        assert all(files[p] == FILES[p] for p in [HIDDEN, *PINS])
    historical = replace(lab.cfg, provider="off", model="", base_url="")
    with TestClient(create_app(historical)) as old:
        assert ok(old.get(url + "/context", headers=auth(REVIEWER))) == preview
        assert old.get(url + "/handoff", headers=auth(REVIEWER)).content == bundle


@pytest.mark.parametrize("damage", ["change", "remove", "inject", "empty-row"])
def test_altered_pin_binding_blocks_history_and_retry(lab, damage):
    preview = lab.preview(None if damage in {"inject", "empty-row"} else PINS)
    tid = lab.submit(preview)
    url = f"{TASKS}/{tid}"
    ok(lab.client.post(url + "/cancel", headers=auth()))
    with lab.sessions.begin() as db:
        if damage == "change":
            db.get(TaskPins, tid).pinned_paths = [TARGET]
        elif damage == "remove":
            db.delete(db.get(TaskPins, tid))
        else:
            db.add(TaskPins(task_id=tid, pinned_paths=[] if damage == "empty-row" else PINS))
    assert lab.client.get(url + "/context", headers=auth()).status_code == 409
    # A matching stored digest alone must not turn a damaged receipt into an accepted replay.
    replay = lab.client.post(TASKS, headers=auth(key="pinned-task"), json=lab.body(preview))
    assert replay.status_code == 409
    assert [t["id"] for t in ok(lab.client.get(TASKS, headers=auth()))] == [tid]
    assert (
        lab.client.post(url + "/retry", headers=auth(key="damaged"), json=CONFIRM).status_code
        == 409
    )
    assert ok(lab.client.get(url, headers=auth()))["retry_id"] is None


def test_retry_replay_verifies_the_existing_child_independently_of_the_parent(lab):
    preview = lab.preview()
    parent = lab.submit(preview)
    url = f"{TASKS}/{parent}"
    ok(lab.client.post(url + "/cancel", headers=auth()))
    headers = auth(key="retry-child")
    retry = url + "/retry"
    child = ok(lab.client.post(retry, headers=headers, json=CONFIRM), 202)
    with lab.sessions.begin() as db:
        db.delete(db.get(TaskPins, child["id"]))
    lab.assert_receipt(parent, preview)
    assert lab.client.post(retry, headers=headers, json=CONFIRM).status_code == 409
    assert ok(lab.client.get(url, headers=auth()))["retry_id"] == child["id"]
    assert {t["id"] for t in ok(lab.client.get(TASKS, headers=auth()))} == {parent, child["id"]}


def test_tampered_pins_block_approval_then_export_and_snapshot(lab):
    preview = lab.preview()
    tid = lab.submit(preview)
    url = f"{TASKS}/{tid}"
    checksum = lab.complete(tid)
    with lab.sessions.begin() as db:
        db.delete(db.get(TaskPins, tid))
    assert lab.approve(tid, checksum).status_code == 409
    assert ok(lab.client.get(url, headers=auth()))["status"] == "pending_review"
    with lab.sessions.begin() as db:
        db.add(TaskPins(task_id=tid, pinned_paths=PINS))
    ok(lab.approve(tid, checksum))
    with lab.sessions.begin() as db:
        db.get(TaskPins, tid).pinned_paths = [TARGET]
    for route in ("/context", "/handoff", "/patch"):
        assert lab.client.get(url + route, headers=auth()).status_code == 409
    confirmation = {"patch_sha256": checksum, "base_revision": preview["revision"]}
    assert lab.client.post(url + "/snapshot", headers=auth(), json=confirmation).status_code == 409
    with lab.sessions() as db:
        assert db.get(Derivation, tid) is None
