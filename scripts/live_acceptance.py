"""Opt-in synthetic end-to-end acceptance. Never submit a working tree or launch a local LLM."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from browser_qa import serve  # noqa: E402
from repomind import handoff_check, materialize, sandbox  # noqa: E402
from repomind.config import Config, Principal  # noqa: E402
from repomind.sample import LIVE_PROMPT, SAMPLE_FILES  # noqa: E402
from repomind.snapshots import digest  # noqa: E402
from repomind.store import open_store  # noqa: E402
from repomind.worker import work_once  # noqa: E402

MODEL = "nvidia/nemotron-3.5-super-vl:free"
GATEWAY = "https://ai-gateway.kilo.ai/api/v1"
PINS = ["shop/pricing.py", "tests/test_checkout.py"]
COUNT = re.compile(r"unittest · (\d+) 项通过")
# Never sent to the model. Original tests are restored before hidden checks.
HELD_OUT = """import unittest
from shop.pricing import discount_for
from shop.orders import OrderStatus

class IndependentChecks(unittest.TestCase):
    def test_lower(self):
        self.assertEqual(discount_for(17549, OrderStatus.OPEN), 0)
    def test_edge(self):
        self.assertEqual(discount_for(17550, OrderStatus.OPEN), 1230)
    def test_above(self):
        self.assertEqual(discount_for(17551, OrderStatus.OPEN), 1230)
    def test_double(self):
        self.assertEqual(discount_for(35100, OrderStatus.OPEN), 1230)
    def test_zero(self):
        self.assertEqual(discount_for(0, OrderStatus.OPEN), 0)
    def test_paid(self):
        self.assertEqual(discount_for(20000, OrderStatus.PAID), 1230)
    def test_refunded(self):
        self.assertEqual(discount_for(17550, OrderStatus.REFUNDED), 0)
    def test_large_refunded(self):
        self.assertEqual(discount_for(800000, OrderStatus.REFUNDED), 0)
"""


def require(ok, stage):
    if not ok:
        raise RuntimeError(stage)


def write(path, value):
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as fh:
        fh.write(value)
    os.replace(fh.name, path)


def save(folder, report):
    write(
        folder / "report.json", (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode()
    )


def docker(*args, password=None):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "USERPROFILE",
            "HOME",
            "APPDATA",
            "LOCALAPPDATA",
            "TEMP",
            "TMP",
            "PROGRAMFILES",
            "PROGRAMDATA",
            "COMSPEC",
            "DOCKER_CONFIG",
        }
    }
    if password:
        env["POSTGRES_PASSWORD"] = password
    return subprocess.run(
        ["docker", *args], env=env, timeout=40, capture_output=True, text=True, errors="replace"
    )


@contextmanager
def database():
    password = secrets.token_hex(24)
    job = docker(
        "run",
        "--rm",
        "-d",
        "--pull=never",
        "--cpus=1",
        "--memory=384m",
        "--name",
        "repomind-live-" + secrets.token_hex(6),
        "-e",
        "POSTGRES_PASSWORD",
        "-e",
        "POSTGRES_DB=repomind",
        "-p",
        "127.0.0.1::5432",
        "postgres:17-alpine",
        password=password,
    )
    cid = job.stdout.strip()
    require(job.returncode == 0 and re.fullmatch("[a-f0-9]{64}", cid), "postgres_start")
    try:
        listen = docker("port", cid, "5432/tcp").stdout.strip()
        require(re.fullmatch(r"127\.0\.0\.1:\d+", listen), "postgres_bind")
        for _ in range(50):
            if not docker(
                "exec", cid, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"
            ).returncode:
                break
            time.sleep(0.4)
        else:
            raise RuntimeError("postgres_ready")
        yield f"postgresql+psycopg://postgres:{password}@{listen}/repomind"
    finally:
        require(not docker("stop", "-t", "2", cid).returncode, "postgres_cleanup")


def bundle():
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        for path, body in SAMPLE_FILES.items():
            z.writestr("orbit/" + path, body)
    return raw.getvalue()


def checked(data, n):
    match = COUNT.search(data["detail"])
    require(data["status"] == "passed" and match and int(match[1]) == n, "docker_assertions")
    return int(match[1])


def oracle(updated):
    require(set(updated) == set(SAMPLE_FILES), "sample_shape")
    changed = {k for k in updated if updated[k] != SAMPLE_FILES[k]}
    require(changed == set(PINS), "unexpected_files")
    checks = sandbox.verify(SAMPLE_FILES, updated, run_tests=True)
    require(all(row["status"] == "passed" for row in checks), "generated_suite")
    count = checked(checks[-1], 12)
    # Exercise the submitted tests against the unchanged product separately.
    # A successful candidate alone does not prove the new tests detect the bug.
    generated = sandbox._docker_test({**SAMPLE_FILES, PINS[1]: updated[PINS[1]]})
    require(
        generated["status"] == "failed" and "AssertionError" in generated["detail"],
        "generated_negative_control",
    )
    hidden = {**SAMPLE_FILES, "tests/test_independent.py": HELD_OUT}
    negative = sandbox._docker_test(hidden)
    require(
        negative["status"] == "failed" and "AssertionError" in negative["detail"],
        "negative_control",
    )
    hidden["shop/pricing.py"] = updated["shop/pricing.py"]
    separate = checked(sandbox._docker_test(hidden), 16)
    return dict(
        visible=count,
        original=8,
        independent=separate - 8,
        baseline_rejected=True,
        generated_rejected_baseline=True,
    )


def browser(origin, tid, folder, reviewer, *, verified_oss_patch=None):
    allowed = {
        "SYSTEMROOT",
        "PATH",
        "USERPROFILE",
        "LOCALAPPDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "TEMP",
        "TMP",
        "HOMEDRIVE",
        "HOMEPATH",
        "COMSPEC",
        "APPDATA",
        "SYSTEMDRIVE",
        "HOME",
        "LANG",
        "QA_BROWSER",
        "NODE_PATH",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env["REPOMIND_QA_REVIEWER"] = reviewer
    if verified_oss_patch is not None:
        require(re.fullmatch("[0-9a-f]{64}", verified_oss_patch), "verified_patch")
        env["REPOMIND_QA_OSS_PATCH"] = verified_oss_patch
    result = subprocess.run(
        ["node", "qa/live_review.cjs", origin, folder, tid],
        cwd=ROOT,
        env=env,
        timeout=120,
        capture_output=True,
    )
    if result.returncode:
        tag = re.search(rb"Review QA failed at ([a-z]+)", result.stderr)
        raise RuntimeError("browser_" + (tag[1].decode() if tag else "unavailable"))
    return json.loads(result.stdout)


def execute(cfg, worker, dev, reviewer, folder, report):
    with (
        serve(cfg) as url,
        httpx.Client(
            base_url=url + "/api/",
            headers={"Authorization": "Bearer " + dev},
            timeout=45,
            trust_env=False,
        ) as api,
    ):
        repo = api.post("repos", files={"file": ("orbit.zip", bundle())}).raise_for_status().json()
        require(repo["revision"] == digest(SAMPLE_FILES), "upload")
        query = dict(
            repo_id=repo["id"], prompt=LIVE_PROMPT, pinned_paths=PINS, excluded_paths=["README.md"]
        )
        preview = api.post("context/preview", json=query).raise_for_status().json()
        require(
            preview["pinned_paths"] == PINS and "README.md" not in preview["inventory"], "scope"
        )
        data = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
        idem = {"Idempotency-Key": secrets.token_hex(16)}
        task = api.post("tasks", json=data, headers=idem).raise_for_status().json()
        tid = task["id"]
        require(
            api.post("tasks", json=data, headers=idem).raise_for_status().json()["id"] == tid,
            "idempotency",
        )
        path = "tasks/" + tid

        def get(s=""):
            return api.get(path + s).raise_for_status().json()

        report.update(
            stage="queued",
            task=tid,
            base=repo["revision"],
            context=preview["digest"],
            idempotency=True,
        )
        save(folder, report)
        print("task queued; requesting remote plan and edits", flush=True)
        engine, sessions = open_store(worker.database)
        try:
            require(work_once(worker, sessions), "worker")
        finally:
            engine.dispose()
        task = get()
        stages = get("/attempts")["attempts"]
        report.update(
            stage=task["status"],
            usage=task["usage"],
            stages=[item["stage"] for item in stages],
            event_kinds=[item["kind"] for item in get("/events")],
            diagnosis=(task.get("diagnosis") or {}).get("code"),
        )
        report["worker_checks"] = [c["status"] for c in task["checks"]]
        if task["diff"]:
            write(folder / "candidate.patch", task["diff"].encode())
        if any(c["status"] == "failed" for c in task["checks"]):
            report["failed_checks"] = [c["name"] for c in task["checks"] if c["status"] == "failed"]
        save(folder, report)
        print("worker", task["status"], report["diagnosis"], task["usage"], flush=True)
        require(task["status"] == "pending_review" and task["mode"] == "remote", "worker_result")
        calls = task["usage"]["calls"]
        require(
            2 <= calls <= 3 and calls == len(stages) and api.get("quota").json()["used"] == calls,
            "accounting",
        )
        require(all(s["path"] != "README.md" for a in stages for s in a["spans"]), "exclusion")
        raw = task["diff"].encode()
        evidence = get("/evidence")
        require(
            evidence["status"] == "recorded"
            and evidence["patch_sha256"] == sha256(raw).hexdigest(),
            "evidence",
        )
        gate = get("/gate")
        require(gate["verdict"] != "block", "policy_blocked")
        require(api.get(path + "/handoff").status_code == 409, "premature_export")
        require(
            api.post(
                path + "/review", json={"decision": "approve", "comment": "negative control"}
            ).status_code
            == 403,
            "self_approval",
        )
        updated = materialize.apply_patch(SAMPLE_FILES, task["diff"])
        report.update(
            stage="reviewable",
            patch=sha256(raw).hexdigest(),
            result=digest(updated),
            policy=gate["verdict"],
            checks=[c["status"] for c in task["checks"]],
            files=gate["changed"],
        )
        save(folder, report)
        require(
            len(task["checks"]) == 4 and all(c["status"] == "passed" for c in task["checks"]),
            "worker_verified",
        )
        report["docker"] = oracle(updated)
        report.update(stage="docker_passed")
        save(folder, report)
        print("verified", report["docker"], flush=True)
        report["browser"] = browser(url, tid, folder, reviewer)
        approved = get()
        require(
            approved["status"] == "approved" and approved["review"]["actor"] == "QA-Reviewer",
            "approval",
        )
        archive = (folder / "review.zip").read_bytes()
        require(api.get(path + "/handoff").raise_for_status().content == archive, "browser_zip")
        require(api.get(path + "/patch").raise_for_status().content == raw, "patch")
        child = (
            api.post(
                path + "/snapshot",
                json={"base_revision": repo["revision"], "patch_sha256": report["patch"]},
            )
            .raise_for_status()
            .json()
        )
        require(child["repo"]["revision"] == report["result"], "derivation")
        expected = {k: report[k] for k in ("task", "base", "patch", "context", "result")}
        report["archive"] = sha256(archive).hexdigest()
        offline = handoff_check.verify(archive, expected=expected)
        require(offline["ok"] and not offline["executed_tests"], "handoff")
        args = [
            sys.executable,
            "-I",
            "-S",
            "scripts/verify_handoff.py",
            folder / "review.zip",
            "--json",
        ]
        for key, value in expected.items():
            args.extend(["--expect-" + key, value])
        check = json.loads(subprocess.check_output(args, cwd=ROOT, timeout=35))
        require(check == offline, "offline_cli")
        report.update(verified=offline["expectations"], derived=True, stage="verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--public-sample",
        action="store_true",
        required=True,
        help="Send only the fixed synthetic sample to a public free model",
    )
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()
    log = logging.getLogger("repomind.acceptance")
    log.addHandler(logging.StreamHandler())
    log.setLevel(logging.INFO)
    log.propagate = False
    require(re.fullmatch(r"nvidia/[a-z0-9._-]{1,100}:free", args.model), "model")
    require(
        (ROOT / "web/dist/index.html").is_file()
        and shutil.which("node")
        and shutil.which("docker"),
        "prerequisites",
    )
    image = os.getenv("REPOMIND_TEST_IMAGE", "python:3.12-slim-bookworm")
    require(not docker("image", "inspect", image).returncode, "python_image")
    out = ROOT / ".local/live-acceptance"
    out.mkdir(exist_ok=True, parents=True)
    folder = Path(tempfile.mkdtemp(prefix="trial-", dir=out))
    print("acceptance output:", folder.name, flush=True)
    report = dict(
        provider="kilo",
        model=args.model,
        remote=True,
        fixture="orbit-17550",
        stage="starting",
        ok=False,
    )
    start = time.monotonic()
    try:
        with database() as db:
            dev, reviewer = secrets.token_hex(26), secrets.token_hex(26)
            cfg = Config(
                database=db,
                demo=False,
                embedded=False,
                provider="openai",
                model=args.model,
                public_sample=True,
                verify_sample=True,
                base_url=GATEWAY,
                daily_call_limit=3,
                keys={
                    dev: Principal("Acceptance", "QA-Developer", "developer"),
                    reviewer: Principal("Acceptance", "QA-Reviewer", "reviewer"),
                },
            )
            execute(cfg, replace(cfg, keys={}), dev, reviewer, folder, report)
        report["ok"] = True
        print("PASS: remote worker, Docker, Chrome approval, ZIP and derived snapshot")
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - start, 2)
        save(folder, report)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Provider and DB exceptions can include sensitive text. Only print known stage codes.
        code = (
            str(exc)
            if type(exc) is RuntimeError and re.fullmatch("[a-z_]{1,40}", str(exc))
            else type(exc).__name__
        )
        if isinstance(exc, httpx.HTTPStatusError):
            code += ":" + str(exc.response.status_code)
        print("acceptance failed:", code, file=sys.stderr)
        raise SystemExit(1) from None
