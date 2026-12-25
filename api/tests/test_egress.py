"""What the user previews, confirms and retries must match both wire adapters."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, replace

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import Repo, RouteBinding, Task, TaskPins, TaskScope
from repomind.worker import work_once

AUTHOR, PEER, REVIEWER, OTHER = ("a" * 32, "p" * 32, "r" * 32, "b" * 32)
TEAM = {
    AUTHOR: Principal("alpha", "Alice", "developer"),
    PEER: Principal("alpha", "Ben", "developer"),
    REVIEWER: Principal("alpha", "Cora", "reviewer"),
    OTHER: Principal("beta", "Alice", "developer"),
}
PROMPT = "请在 billing.calculate_total 的订单金额计算中增加固定费用，保留已有测试。"
EXCLUDED = ["omit_dept_714e.py", "tests/test_omit_a31c.py"]
MARKERS = ("omit_dept_714e", "test_omit_a31c", "EXCLUDED_SOURCE_89BF", "EXCLUDED_TEST_F79B")
FILES = {
    "billing.py": "def calculate_total(quantity, unit_price):\n    return quantity * unit_price\n",
    "checkout.py": "from billing import calculate_total\npaid = calculate_total(1, 200)\n",
    "tests/test_billing.py": "from billing import calculate_total\ndef test_total():\n    assert calculate_total(1, 1) > 0\n",
    EXCLUDED[0]: 'from billing import calculate_total\nlabel = "EXCLUDED_SOURCE_89BF"\n',
    EXCLUDED[1]: 'from billing import calculate_total\nlabel = "EXCLUDED_TEST_F79B"\n',
}
PLAN_KEYS = ("inventory", "evidence", "candidate_tests", "import_edges")
PLAN = {"paths": ["billing.py"], "plan": ["核对金额单位", "调整计价逻辑"]}
RETRY = {"confirm_remote": True}
PREVIEW = "/api/context/preview"
TASKS = "/api/tasks"


def auth(token=AUTHOR, key=None):
    headers = {"Authorization": "Bearer " + token}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def upload(client, files):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for path, text in files.items():
            z.writestr("bundle/" + path, text)
    response = client.post(
        "/api/repos", files={"file": ("shop.zip", archive.getvalue())}, headers=auth()
    )
    return response.raise_for_status().json()


def proposal(after, path="billing.py"):
    return {
        "summary": "调整金额",
        "edits": [{"path": path, "before": "return quantity * unit_price", "after": after}],
    }


GOLD = proposal("return quantity * unit_price + 1")


@dataclass
class Workspace:
    client: TestClient
    config: Config
    repo: dict

    @property
    def sessions(self):
        return self.client.app.state.sessions

    @property
    def request(self):
        return {"repo_id": self.repo["id"], "prompt": PROMPT, "excluded_paths": EXCLUDED}

    def preview(self, token=AUTHOR, **changes):
        response = self.client.post(PREVIEW, json={**self.request, **changes}, headers=auth(token))
        return response.raise_for_status().json()

    def body(self, preview):
        return {
            **self.request,
            "mode": "remote",
            "excluded_paths": preview["excluded_paths"],
            **({"pinned_paths": preview["pinned_paths"]} if "pinned_paths" in preview else {}),
            "context_digest": preview["digest"],
            "confirm_remote": True,
        }

    def submit(self, preview, key="scope-create", token=AUTHOR):
        r = self.client.post(TASKS, json=self.body(preview), headers=auth(token, key))
        assert r.status_code == 202, r.text
        assert r.json()["context_digest"] == preview["digest"]
        return r.json()

    def run(self, answers, **worker_changes):
        """Capture actual serialized HTTP requests; no provider methods are stubbed."""
        requests = []
        worker = replace(self.config, keys={}, key="synthetic-worker-only", **worker_changes)

        def handler(request):
            index = len(requests)
            requests.append(request)
            answer = answers[index] if index < len(answers) else 502
            if isinstance(answer, int):
                return httpx.Response(answer)
            text = json.dumps(answer, ensure_ascii=False)
            if worker.provider == "anthropic":
                return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

        work_once(worker, self.sessions, httpx.MockTransport(handler))
        return requests


@pytest.fixture
def lab(tmp_path, request, monkeypatch):
    # Block accidental live requests even if the worker drops its injected transport.
    def forbid(*args, **kwargs):
        pytest.fail("network transport reached during egress test")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbid)
    cfg = Config(
        database=f"sqlite:///{tmp_path}/egress.db",
        demo=False,
        embedded=False,
        keys=TEAM,
        provider=getattr(request, "param", "openai"),
        model="model-fixture-v1",
        base_url="https://service.invalid",
    )
    with TestClient(create_app(cfg)) as client:
        yield Workspace(client, cfg, upload(client, FILES))


def no_exclusions(value):
    assert not any(marker in str(value) for marker in MARKERS)


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
def test_transplant_does_not_reuse_consent_for_new_target_or_mutate_quota(lab):
    c = lab.client
    task = lab.submit(lab.preview())
    assert len(lab.run([PLAN, GOLD])) == 2
    base = TASKS + "/" + task["id"]
    path = base + "/transplant/preview"
    review = (
        c.post(
            base + "/review",
            json={"decision": "approve", "comment": "已检查"},
            headers=auth(REVIEWER),
        )
        .raise_for_status()
        .json()["review"]
    )
    target = upload(c, {**FILES, "billing.py": "# independent change\n" + FILES["billing.py"]})
    data = dict(
        base_revision=review["base_revision"],
        patch_sha256=review["patch_sha256"],
        target_id=target["id"],
        target_revision=target["revision"],
    )
    frozen = ["/api/quota", TASKS, base + "/events", base + "/context", base + "/handoff"]

    def capture():
        return [c.get(endpoint, headers=auth()).raise_for_status().content for endpoint in frozen]

    snapshot = capture()
    assert c.post(path, json=data).status_code == 401
    assert c.post(path, headers=auth(OTHER), json=data).status_code == 404
    for actor in (AUTHOR, PEER, REVIEWER):
        result = c.post(path, headers=auth(actor), json=data).raise_for_status()
        assert result.json()["status"] == "ready"
        assert result.json()["files"][0]["hunks"][0]["target_line"] == 2
        no_exclusions(result.text)
    assert capture() == snapshot

    with lab.sessions.begin() as db:
        db.get(Repo, target["id"]).workspace = "beta"
    foreign = c.post(path, headers=auth(), json=data)
    assert foreign.status_code == 404
    assert (
        foreign.json() == c.post(path, headers=auth(), json={**data, "target_id": "0" * 32}).json()
    )
    with lab.sessions.begin() as db:
        db.get(Repo, target["id"]).workspace = "alpha"
        db.get(TaskScope, task["id"]).digest = "0" * 64
    assert c.post(path, headers=auth(REVIEWER), json=data).status_code == 409


def assert_transmission(requests, preview, *, prompt=PROMPT):
    expected_route = "/v1/messages" if preview["provider"] == "anthropic" else "/chat/completions"
    payloads = []
    for request in requests:
        assert request.url.path == expected_route and request.method == "POST"
        no_exclusions((request.url, request.headers, request.content))
        body = json.loads(request.content)
        assert body["model"] == preview["model"]
        payload = json.loads(body["messages"][-1]["content"])
        assert payload["task"] == prompt
        no_exclusions(payload)
        payloads.append(payload)
    assert payloads[0] == {"task": prompt, **{key: preview[key] for key in PLAN_KEYS}}
    for edit in payloads[1:]:
        assert edit["sources"] == {"billing.py": FILES["billing.py"]}
    return payloads


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("pin", [False, True])
def test_coverage_observation_cannot_change_disclosed_bytes(lab, pin):
    prompt = "复核 `billing.py` 的 `calculate_total`，并核对 `not_known` 的定义。"
    selected = dict(prompt=prompt, pinned_paths=["billing.py"] if pin else [])
    preview = lab.preview(**selected)
    query = {**lab.request, **selected, "context_digest": preview["digest"]}
    reports = []
    captured = []
    for checked in (False, True):
        if checked:
            response = lab.client.post("/api/context/coverage", headers=auth(), json=query)
            output = response.raise_for_status().json()
            assert [i["state"] for i in output["items"]] == ["unique", "unique", "missing"]
            assert output["items"][1]["candidates"][0]["pinned"] == pin
            no_exclusions(output)
            assert preview == lab.preview(**selected)
        task = (
            lab.client.post(
                TASKS,
                json={**lab.body(preview), "prompt": prompt},
                headers=auth(AUTHOR, f"observe-coverage-{int(checked)}"),
            )
            .raise_for_status()
            .json()
        )
        requests = lab.run([PLAN, GOLD])
        assert len(requests) == 2
        payloads = []
        for request in requests:
            no_exclusions((request.url, request.headers, request.content))
            body = json.loads(request.content)
            payloads.append(json.loads(body["messages"][-1]["content"]))
        assert payloads[0] == {
            "task": prompt,
            **{k: preview[k] for k in PLAN_KEYS},
            **({"pinned_paths": ["billing.py"]} if pin else {}),
        }
        assert payloads[1]["sources"] == {"billing.py": FILES["billing.py"]}
        captured.append([request.content for request in requests])
        reports.append(
            lab.client.get(f"{TASKS}/{task['id']}/context", headers=auth())
            .raise_for_status()
            .json()
        )
    assert captured[0] == captured[1]
    assert reports == [preview, preview]


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
def test_preview_matches_wire_including_repair(lab):
    full = lab.preview(excluded_paths=[])
    preview = lab.preview()
    assert full["digest"] != preview["digest"] and preview == lab.preview()
    assert preview == lab.preview(excluded_paths=EXCLUDED[::-1])
    assert not any(
        secret in str(preview) for secret in (lab.config.base_url, AUTHOR, "synthetic-worker-only")
    )
    assert set(full["inventory"]) == set(FILES)
    assert EXCLUDED[1] in full["candidate_tests"]
    assert any(EXCLUDED[0] in edge for edge in full["import_edges"])
    assert all(marker in str(full["evidence"]) for marker in MARKERS[2:])
    assert preview["revision"] == lab.repo["revision"]
    assert preview["provider"] == lab.config.provider and preview["model"] == lab.config.model
    assert preview["file_count"] == len(FILES) and preview["limits"]
    assert set(preview["excluded_paths"]) == set(EXCLUDED)
    assert set(preview["inventory"]) == FILES.keys() - set(EXCLUDED)
    assert "tests/test_billing.py" in preview["candidate_tests"]
    assert preview["import_edges"] and preview["evidence"]
    no_exclusions({key: preview[key] for key in PLAN_KEYS})
    assert lab.client.get(TASKS, headers=auth()).json() == []

    task = lab.submit(preview)
    requests = lab.run([PLAN, proposal("return ("), GOLD])
    assert len(requests) == 3
    plan, first, repair = assert_transmission(requests, preview)
    assert plan["evidence"] and "diagnostic" not in first
    assert repair["diagnostic"] and repair["previous_edits"] == [
        {"path": "billing.py", "after": "return ("}
    ]
    url = TASKS + "/" + task["id"]
    finished = lab.client.get(url, headers=auth()).json()
    assert finished["status"] == "pending_review" and finished["usage"]["calls"] == 3
    assert finished["context_digest"] == preview["digest"]
    assert "return quantity * unit_price + 1" in finished["diff"]
    no_exclusions(finished["refs"])
    assert lab.client.get(url + "/context", headers=auth()).json() == preview


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("crowded", ["six", "characters", "dedupe"])
def test_pinned_context_survives_adverse_planner_and_repair(lab, crowded):
    # Long files force a choice between instructions from a real user and a planner.
    # Inputs are generated fixtures; assertions inspect actual HTTP bytes.
    extra = [f"doc_{i}.md" for i in range(6)]
    pins = ["z_rule.py", "z_reference.md"]
    files = {**FILES, **{name: "field\n" * 800 for name in extra}}
    files[pins[0]] = "# fallback\n" * 1200 + FILES["billing.py"] + "# note\n" * 1200
    files[pins[1]] = "intro\n" * 2100
    if crowded != "characters":
        files.update({name: "tiny\n" for name in [*extra, pins[1]]})
    lab.repo = upload(lab.client, files)
    preview = lab.preview(pinned_paths=pins)
    assert preview["inventory"][:2] == sorted(pins)
    assert [r["path"] for r in preview["evidence"][:2]] == sorted(pins)
    owner = lab.submit(preview)
    selected = extra if crowded != "dedupe" else [pins[0], extra[0], extra[0], pins[1]]
    invalid = proposal("return (", pins[0])
    fixed = proposal("return quantity * unit_price + 1", pins[0])
    calls = lab.run([dict(PLAN, paths=selected), invalid, fixed])
    assert len(calls) == 3
    for req in calls:
        no_exclusions(req.content)
        assert b"context_digest" not in req.content and b"excluded_paths" not in req.content
    planning, first, repair = [json.loads(r.content) for r in calls]
    system = planning.get("system") or planning["messages"][0]["content"]
    assert "pinned_paths" in system
    assert json.loads(planning["messages"][-1]["content"]) == {
        "task": PROMPT,
        **{k: preview[k] for k in (*PLAN_KEYS, "pinned_paths")},
    }
    edit, correction = [json.loads(b["messages"][-1]["content"]) for b in (first, repair)]
    assert "diagnostic" not in edit and correction["diagnostic"]
    sources = edit["sources"]
    assert sources == correction["sources"]
    assert {w["path"]: w["text"] for w in preview["pinned_windows"]} == {
        k: sources[k] for k in pins
    }
    assert all("pinned_windows" not in str(json.loads(req.content)) for req in calls)
    assert list(sources) == sorted(pins) + extra[: 4 if crowded == "six" else 1]
    assert "return quantity * unit_price" in sources[pins[0]]
    assert all(len(v) <= 11_000 and v in files[k] for k, v in sources.items())
    if crowded == "characters":
        assert [len(v) for v in sources.values()] == [11_000, 11_000, 4_000]
    result = lab.client.get(f"{TASKS}/{owner['id']}", headers=auth()).json()
    assert result["status"] == "pending_review", result["error"]
    assert result["usage"]["calls"] == 3
    assert [r["path"] for r in result["refs"][:2]] == sorted(pins)
    assert pins[0] in result["diff"] and pins[1] not in result["diff"]


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("phase", ["planner", "editor"])
def test_pinned_context_does_not_authorize_displaced_files(lab, phase):
    paths = [f"stub{i}.py" for i in range(6)]
    lab.repo = upload(lab.client, {**FILES, **dict.fromkeys(paths, FILES["billing.py"])})
    preview = lab.preview(pinned_paths=["billing.py", "checkout.py"])
    task = lab.submit(preview)
    if phase == "planner":
        # Illegal index six would be hidden by capping the combined list too early.
        answers = [dict(PLAN, paths=[*paths[:-1], EXCLUDED[0]])]
    else:
        answers = [dict(PLAN, paths=paths), proposal("return 1", paths[-1])]
    calls = lab.run(answers)
    assert len(calls) == len(answers)
    for call in calls:
        no_exclusions(call.content)
    if phase == "editor":
        edit = json.loads(json.loads(calls[1].content)["messages"][-1]["content"])
        assert list(edit["sources"]) == ["billing.py", "checkout.py", *paths[:4]]
    result = lab.client.get(f"{TASKS}/{task['id']}", headers=auth()).json()
    assert result["status"] == "failed" and result["diff"] == ""
    assert result["diagnosis"]["code"] == ("plan_scope" if phase == "planner" else "edit_scope")


@pytest.mark.parametrize(
    "replacement",
    [None, [], "checkout.py", [EXCLUDED[0]], ["billing.py"], ["checkout.py"] * 2, "delete"],
)
def test_worker_pin_drift_makes_no_http_call(lab, replacement):
    task = lab.submit(lab.preview(pinned_paths=["checkout.py"]))
    url = f"{TASKS}/{task['id']}"
    with lab.sessions.begin() as db:
        row = db.get(TaskPins, task["id"])
        if replacement == "delete":
            db.delete(row)
        else:
            row.pinned_paths = replacement
    assert lab.run([PLAN, GOLD]) == []
    assert lab.client.get(url + "/context", headers=auth()).status_code == 409
    result = lab.client.get(url, headers=auth()).json()
    assert result["status"] == "failed" and result["usage"]["calls"] == 0


def test_preview_and_receipt_authentication_boundaries(lab):
    client = lab.client
    assert client.post(PREVIEW, json=lab.request).status_code == 401
    for user, code in ((REVIEWER, 403), (OTHER, 404)):
        assert client.post(PREVIEW, json=lab.request, headers=auth(user)).status_code == code
    preview = lab.preview()
    peer_preview = lab.preview(PEER)
    assert peer_preview["inventory"] == preview["inventory"]
    assert peer_preview["digest"] != preview["digest"]
    assert (
        client.post(TASKS, json=lab.body(preview), headers=auth(PEER, "peer-replay")).status_code
        == 409
    )
    for user, code in ((REVIEWER, 403), (OTHER, 404)):
        r = client.post(TASKS, json=lab.body(preview), headers=auth(user, "scope-denied"))
        assert r.status_code == code
    task = lab.submit(preview)
    context = f"{TASKS}/{task['id']}/context"
    assert client.get(context).status_code == 401
    for user in (AUTHOR, PEER, REVIEWER):
        assert client.get(context, headers=auth(user)).json() == preview
        assert (
            client.get(TASKS, headers=auth(user)).json()[0]["context_digest"] == preview["digest"]
        )
    denied = client.get(context, headers=auth(OTHER))
    assert denied.status_code == 404 and preview["digest"] not in denied.text
    assert client.get(TASKS, headers=auth(OTHER)).json() == []


def test_no_match_inventory_fallback_cannot_restore_exclusions(lab):
    # No lexical evidence: the planner still receives an inventory. It must be built
    # from approved files, not the original repository's list of names or index.
    prompt = "zqyytthhnv"
    preview = lab.preview(prompt=prompt)
    assert preview["evidence"] == [] and preview["candidate_tests"] == []
    assert set(preview["inventory"]) == FILES.keys() - set(EXCLUDED)
    response = lab.client.post(
        TASKS, json=dict(lab.body(preview), prompt=prompt), headers=auth(key="empty-context")
    )
    assert response.status_code == 202
    task = response.json()
    # A stale lexical cache does not substitute for the snapshot-bound preview.
    with lab.sessions.begin() as db:
        db.get(Repo, task["repo_id"]).graph = {"files": [], "edges": [], "chunks": []}
    requests = lab.run([PLAN, GOLD])
    assert len(requests) == 2
    assert_transmission(requests, preview, prompt=prompt)
    result = lab.client.get(TASKS + "/" + task["id"], headers=auth()).json()
    assert result["status"] == "pending_review"


def test_edit_context_windows_obey_the_previewed_character_limits(lab):
    large = {
        f"fixture_{name}.py": ("# " + name * 100 + "\n") * 170 + "# TAIL_NOT_SHARED\n"
        for name in "abc"
    }
    lab.repo = upload(lab.client, {**FILES, **large})
    preview = lab.preview()
    task = lab.submit(preview)
    selected = ["billing.py", *large]
    requests = lab.run([dict(PLAN, paths=selected), GOLD])
    assert len(requests) == 2
    for request in requests:
        no_exclusions(request.content)
        assert b"TAIL_NOT_SHARED" not in request.content
    plan, edit = [
        json.loads(json.loads(request.content)["messages"][-1]["content"]) for request in requests
    ]
    assert plan == {"task": PROMPT, **{key: preview[key] for key in PLAN_KEYS}}
    sources = edit["sources"]
    limits = preview["limits"]
    assert set(sources) == set(selected) and len(sources) <= limits["files"]
    assert max(map(len, sources.values())) == limits["per_file"]
    assert sum(map(len, sources.values())) == limits["characters"]
    for path, text in sources.items():
        assert text and text in {**FILES, **large}[path]
    assert (
        lab.client.get(f"{TASKS}/{task['id']}", headers=auth()).json()["status"] == "pending_review"
    )


def test_exact_paths_and_explicit_confirmation(lab):
    client = lab.client
    for path in ("missing.py", "Billing.py", "./billing.py", "tests/", "tests/*", "../billing.py"):
        bad = dict(lab.request, excluded_paths=[path])
        assert client.post(PREVIEW, json=bad, headers=auth()).status_code == 422
    for excluded in ([EXCLUDED[0]] * 2, [" billing.py "], list(FILES)):
        bad = dict(lab.request, excluded_paths=excluded)
        assert client.post(PREVIEW, json=bad, headers=auth()).status_code == 422
    body = lab.body(lab.preview())
    for missing in ("confirm_remote", "context_digest"):
        incomplete = {k: v for k, v in body.items() if k != missing}
        assert (
            client.post(TASKS, json=incomplete, headers=auth(key="scope-missing")).status_code
            == 422
        )
    for value in (False, 1, "true", None):
        response = client.post(
            TASKS, json=dict(body, confirm_remote=value), headers=auth(key="scope-invalid")
        )
        assert response.status_code == 422
    assert client.get(TASKS, headers=auth()).json() == []


def test_omitted_exclusions_only_replay_an_empty_exclusion_list(lab):
    for excluded, expected_status in ((EXCLUDED, 409), ([], 202)):
        preview = lab.preview(excluded_paths=excluded)
        body = lab.body(preview)
        del body["excluded_paths"]
        response = lab.client.post(TASKS, json=body, headers=auth(key="omitted-paths"))
        assert response.status_code == expected_status
    assert response.json()["context_digest"] == preview["digest"]
    assert len(lab.client.get(TASKS, headers=auth()).json()) == 1


def test_mismatch_rejected_before_idempotency_is_consumed(lab):
    client, preview = lab.client, lab.preview()
    other_repo = upload(client, {**FILES, "extra.py": "extra = 1\n"})
    body = lab.body(preview)
    for change in (
        {"repo_id": other_repo["id"]},
        {"prompt": PROMPT + " 附加另一条要求。"},
        {"excluded_paths": []},
        {"context_digest": "0" * 64},
    ):
        response = client.post(TASKS, json={**body, **change}, headers=auth(key="scope-create"))
        assert response.status_code == 409
    assert client.get(TASKS, headers=auth()).json() == []
    task = lab.submit(preview)
    assert lab.submit(preview)["id"] == task["id"]
    unfiltered = lab.preview(excluded_paths=[])
    response = client.post(TASKS, json=lab.body(unfiltered), headers=auth(key="scope-create"))
    assert response.status_code == 409
    # A peer's independent consent and identical client key are not the author's receipt.
    peer = lab.submit(lab.preview(PEER), token=PEER)
    assert peer["id"] != task["id"] and peer["requested_by"] == "Ben"
    assert len(client.get(TASKS, headers=auth()).json()) == 2


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
@pytest.mark.parametrize("phase", ["planner", "editor"])
def test_model_cannot_restore_an_excluded_file(lab, phase):
    preview = lab.preview()
    task = lab.submit(preview)
    if phase == "planner":
        answers = [dict(PLAN, paths=["billing.py", EXCLUDED[0]])]
    else:
        answers = [PLAN, proposal("return 0", EXCLUDED[0])]
    requests = lab.run(answers)
    assert len(requests) == len(answers)
    assert_transmission(requests, preview)
    result = lab.client.get(TASKS + "/" + task["id"], headers=auth()).json()
    assert result["status"] == "failed" and result["diff"] == ""
    assert result["diagnosis"]["code"] == ("plan_scope" if phase == "planner" else "edit_scope")


@pytest.mark.parametrize("lab", ["openai", "anthropic"], indirect=True)
def test_retry_inherits_the_same_scope_and_requires_fresh_confirmation(lab):
    client, preview = lab.client, lab.preview()
    task = lab.submit(preview)
    parent = TASKS + "/" + task["id"]
    first = lab.run([429])
    assert len(first) == 1
    assert_transmission(first, preview)
    assert client.get(parent, headers=auth()).json()["diagnosis"]["code"] == "provider_rate_limit"
    retry = parent + "/retry"
    for token, status in ((OTHER, 404), (PEER, 403), (REVIEWER, 403)):
        assert (
            client.post(retry, json=RETRY, headers=auth(token, "scope-retry")).status_code == status
        )
    for change in ({}, {"confirm_remote": False}, {**RETRY, "excluded_paths": []}):
        assert client.post(retry, json=change, headers=auth(key="scope-retry")).status_code == 422
    assert client.post(retry, json=RETRY, headers=auth(key="scope-create")).status_code == 409
    response = client.post(retry, json=RETRY, headers=auth(key="scope-retry"))
    assert response.status_code == 202
    child = response.json()
    assert child["retry_of"] == task["id"] and child["context_digest"] == preview["digest"]
    assert client.post(retry, json=RETRY, headers=auth(key="scope-retry")).json() == child
    assert (
        client.post(TASKS, json=lab.body(preview), headers=auth(key="scope-retry")).status_code
        == 409
    )
    with lab.sessions() as db:
        for tid in (task["id"], child["id"]):
            row = db.get(TaskScope, tid)
            assert row.digest == preview["digest"] and row.provider == lab.config.provider
            assert row.excluded_paths == preview["excluded_paths"]
            assert client.get(f"{TASKS}/{tid}/context", headers=auth(REVIEWER)).json() == preview
    second = lab.run([PLAN, GOLD])
    assert len(second) == 2
    assert_transmission(second, preview)
    assert (
        client.get(TASKS + "/" + child["id"], headers=auth()).json()["status"] == "pending_review"
    )


@pytest.mark.parametrize("drift", ["model", "base_url", "provider"])
def test_changed_model_or_route_never_reuses_original_consent(lab, drift):
    preview = lab.preview()
    change = {
        drift: {
            "model": "different-model",
            "base_url": "https://second.invalid",
            "provider": "anthropic",
        }[drift]
    }
    with TestClient(create_app(replace(lab.config, **change))) as revised:
        new = revised.post(PREVIEW, json=lab.request, headers=auth()).raise_for_status().json()
        assert new["digest"] != preview["digest"]
        assert (
            revised.post(TASKS, json=lab.body(preview), headers=auth(key="scope-drift")).status_code
            == 409
        )
    task = lab.submit(preview)
    assert lab.run([], **change) == []
    stored = lab.client.get(TASKS + "/" + task["id"], headers=auth()).json()
    assert stored["status"] == "failed" and stored["usage"]["calls"] == 0


@pytest.mark.parametrize(
    "corrupt",
    ["missing", "digest", "excluded_paths", "provider", "snapshot", "revision", "prompt", "route"],
)
def test_worker_fails_closed_before_any_remote_request(lab, corrupt):
    preview = lab.preview()
    task = lab.submit(preview)
    url = TASKS + "/" + task["id"]
    with lab.sessions.begin() as db:
        scope = db.get(TaskScope, task["id"])
        repo = db.get(Repo, task["repo_id"])
        if corrupt == "missing":
            db.delete(scope)
        elif corrupt == "digest":
            scope.digest = "0" * 64
        elif corrupt == "excluded_paths":
            scope.excluded_paths = []
        elif corrupt == "provider":
            scope.provider = "anthropic"
        elif corrupt == "snapshot":
            repo.files = {**repo.files, "billing.py": "unreviewed = 1\n"}
        elif corrupt == "revision":
            repo.revision = "0" * 64
        elif corrupt == "prompt":
            db.get(Task, task["id"]).prompt = "与已确认预览不同的新需求"
        elif corrupt == "route":
            db.get(RouteBinding, task["id"]).route_id = "0" * 64
    if corrupt == "missing":
        assert lab.client.get(url + "/context", headers=auth()).status_code == 409
    assert lab.run([]) == []
    stored = lab.client.get(url, headers=auth()).json()
    assert stored["status"] == "failed" and stored["usage"]["calls"] == 0
    if corrupt in ("missing", "digest", "excluded_paths", "provider"):
        assert stored["diagnosis"]["code"] == "context_changed"
    retry = lab.client.post(url + "/retry", json=RETRY, headers=auth(key="retry-drift"))
    assert retry.status_code == 409
