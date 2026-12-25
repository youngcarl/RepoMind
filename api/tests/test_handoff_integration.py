"""The offline verifier must agree with live, independently approved API deliveries."""

import io
import json
import os
import subprocess
import sys
import zipfile
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES
from repomind.snapshots import digest
from repomind.worker import work_once

CLI = Path(__file__).resolve().parents[2] / "scripts/verify_handoff.py"
TARGET = "shop/库存 规则.py"
SOURCE = "note = 'SYNTHETIC_SOURCE_CANARY'\ndef available(stock, held):\n    return stock - held"
FILES = {**SAMPLE_FILES, TARGET: SOURCE, "README.md": "SYNTHETIC_EXCLUDED_CANARY\n"}
PINS = ["shop/pricing.py", TARGET]
EDIT = dict(path=TARGET, before="return stock - held", after="return max(0, stock - held)")
REVIEW = {"Authorization": "Bearer reviewer"}


def _remote(c, cfg):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        for name, text in FILES.items():
            archive.writestr(name, text)
    upload = c.post("/api/repos", files={"file": ("shop.zip", source.getvalue())})
    repo = upload.raise_for_status().json()
    assert repo["revision"] == digest(FILES)
    query = dict(
        repo_id=repo["id"],
        prompt="限制可用库存下限 SYNTHETIC_PROMPT_CANARY",
        pinned_paths=PINS,
        excluded_paths=["README.md"],
    )
    preview = c.post("/api/context/preview", json=query).raise_for_status().json()
    assert preview["pinned_paths"] == PINS
    request = dict(**query, mode="remote", context_digest=preview["digest"], confirm_remote=True)
    response = c.post("/api/tasks", json=request, headers={"Idempotency-Key": "handoff-fixture"})
    url = "/api/tasks/" + response.raise_for_status().json()["id"]
    replies = iter(
        [
            {"paths": [TARGET], "plan": ["核对预留量", "修正库存下限"]},
            {"summary": "SYNTHETIC_SUMMARY_CANARY", "edits": [EDIT]},
        ]
    )

    def reply(request):
        assert b"SYNTHETIC_EXCLUDED_CANARY" not in request.content
        message = {"content": json.dumps(next(replies))}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, c.app.state.sessions, httpx.MockTransport(reply))
    task = c.get(url).raise_for_status().json()
    assert task["context_digest"] == preview["digest"]
    assert c.get(url + "/context").raise_for_status().json() == preview
    return task


def _resolve(c, url, patch):
    threads = url + "/threads"
    anchor = dict(path=TARGET, line=3, side="new", body="SYNTHETIC_THREAD_CANARY")
    data = dict(**anchor, revision=0, patch_sha256=patch)
    opened = c.post(threads, headers=REVIEW, json=data).raise_for_status().json()
    item = threads + "/" + opened["threads"][0]["id"]
    answer = dict(revision=opened["revision"], patch_sha256=patch, body="已有下限保护")
    replied = c.post(item + "/reply", json=answer).raise_for_status().json()
    binding = dict(revision=replied["revision"], patch_sha256=patch)
    closed = c.post(item + "/resolve", headers=REVIEW, json=binding).raise_for_status().json()
    return closed["revision"]


@dataclass(frozen=True)
class Delivery:
    archive: Path
    anchors: dict[str, str]
    files: int
    threads: int


@pytest.fixture(scope="module", params=["demo", "remote"])
def delivery(request, tmp_path_factory):
    root = tmp_path_factory.mktemp("handoff")
    remote = request.param == "remote"
    cfg = Config(database=f"sqlite:///{root.as_posix()}/fixture.db", embedded=False)
    if remote:
        cfg = replace(
            cfg,
            demo=False,
            provider="openai",
            model="fixture",
            base_url="https://fixture.invalid/v1",
            keys={
                "owner": Principal("team", "Author", "developer"),
                "reviewer": Principal("team", "Reviewer", "reviewer"),
            },
        )

    def offline(*args, **kwargs):
        pytest.fail("unexpected outbound request")

    with pytest.MonkeyPatch.context() as guard, TestClient(create_app(cfg)) as c:
        guard.setattr(httpx.HTTPTransport, "handle_request", offline)
        if remote:
            c.headers["Authorization"] = "Bearer owner"
            task = _remote(c, cfg)
        else:
            task = c.get("/api/tasks").raise_for_status().json()[0]
        assert task["mode"] == request.param and task["status"] == "pending_review"
        url = "/api/tasks/" + task["id"]
        patch = sha256(task["diff"].encode()).hexdigest()
        decision = dict(decision="approve", comment="SYNTHETIC_REVIEW_CANARY", patch_sha256=patch)
        if remote:
            decision["thread_revision"] = _resolve(c, url, patch)
        reviewer = REVIEW if remote else {"X-Demo-Role": "reviewer"}
        approved = (
            c.post(url + "/review", headers=reviewer, json=decision).raise_for_status().json()
        )
        base = c.get("/api/repos/" + task["repo_id"]).raise_for_status().json()["revision"]
        confirmation = dict(base_revision=base, patch_sha256=patch)
        assert confirmation.items() <= approved["review"].items()
        data = c.get(url + "/handoff").raise_for_status().content
        child = c.post(url + "/snapshot", json=confirmation).raise_for_status().json()
        result = child["repo"]["revision"]
        assert result == child["derivation"]["head_revision"] != base
        assert c.get(url + "/handoff").raise_for_status().content == data
        anchors = dict(
            task=task["id"], base=base, patch=patch, result=result, archive=sha256(data).hexdigest()
        )
        if remote:
            anchors["context"] = task["context_digest"]
            assert result == digest(
                {**FILES, TARGET: SOURCE.replace(EDIT["before"], EDIT["after"])}
            )
    archive = root / "复核 交付包.zip"
    archive.write_bytes(data)
    return Delivery(archive, anchors, len(child["derivation"]["changed_paths"]), int(remote))


def test_export_matches_real_derivation(delivery):
    assert delivery.files == (1 if "context" in delivery.anchors else 2)
    with zipfile.ZipFile(delivery.archive) as bundle:
        assert sha256(bundle.read("change.patch")).hexdigest() == delivery.anchors["patch"]
        report = json.loads(bundle.read("verification.json"))
        assert report["integrity"]["result_revision"] == delivery.anchors["result"]
        if "context" in delivery.anchors:
            assert bundle.read("source/" + TARGET) == SOURCE.encode()
            assert report["context"]["pinned_paths"] == PINS
            assert report["context"]["digest"] == delivery.anchors["context"]
            assert report["discussions"]["resolved"] == [dict(path=TARGET, line=3, side="new")]


# Exercise the unmodified script directly first. A second invocation adds an audit
# tripwire for observable side effects; syntax checks may compile but not run source.
_AUDITED = """
import os, runpy, sys
def stop_side_effects(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.system")):
        os._exit(97)
    if event == "exec" and "SYNTHETIC_SOURCE_CANARY" in args[0].co_consts:
        os._exit(98)
sys.addaudithook(stop_side_effects)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _run(delivery, cwd, anchors, *, mismatch=None, audit=False):
    cwd.mkdir(exist_ok=True)
    # A downloaded archive can sit beside unrelated, untrusted Python modules.
    poison = b"raise RuntimeError('SYNTHETIC_CWD_CANARY')\n"
    for name in ("json.py", "zipfile.py", "sitecustomize.py", "repomind.py", "verify_handoff.py"):
        (cwd / name).write_bytes(poison)
    before = set(cwd.iterdir())
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL") if k in os.environ}
    env["PYTHONPATH"] = str(cwd)
    args = [sys.executable, "-I", "-S"]
    if audit:
        args.extend(["-c", _AUDITED])
    args.extend([str(CLI), str(delivery.archive), "--json"])
    for key, value in anchors.items():
        args.extend(["--expect-" + key, value])
    run = subprocess.run(
        args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15
    )
    assert run.stderr == b""
    assert run.returncode == (1 if mismatch else 0), (mismatch, run.returncode)
    assert set(cwd.iterdir()) == before
    assert all(path.read_bytes() == poison for path in before)
    assert b"SYNTHETIC_" not in run.stdout
    report = json.loads(run.stdout)
    assert "SYNTHETIC_" not in str(report) and TARGET not in str(report)
    if mismatch:
        assert report["ok"] is False and report["code"] == "expect_" + mismatch
        return
    expected = delivery.anchors
    assert report["ok"] is True
    assert report["task_id"] == expected["task"]
    assert report["base_revision"] == expected["base"]
    assert report["patch_sha256"] == expected["patch"]
    assert report["result_revision"] == expected["result"]
    assert report["archive_sha256"] == expected["archive"]
    assert report["context_digest"] == expected.get("context")
    for key, count in (("changed_files", delivery.files), ("resolved_threads", delivery.threads)):
        assert type(report[key]) is int and report[key] == count


@pytest.mark.parametrize("anchored", [False, True], ids=["standalone", "all-anchors"])
def test_verify_live_export(delivery, tmp_path, anchored):
    _run(delivery, tmp_path / "不可信 目录", delivery.anchors if anchored else {})


def test_each_external_anchor_checked_independently(delivery, tmp_path):
    for name, value in delivery.anchors.items():
        # Preserve length and lowercase hex syntax: these are mismatches, not CLI usage errors.
        altered = ("0" if value[0] != "0" else "1") + value[1:]
        anchors = {**delivery.anchors, name: altered}
        _run(delivery, tmp_path / name, anchors, mismatch=name)


def test_verification_does_not_run_source_spawn_processes_or_connect(delivery, tmp_path):
    _run(delivery, tmp_path / "audited", delivery.anchors, audit=True)
