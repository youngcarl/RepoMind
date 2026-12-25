"""Drive actual task admission, queue, graph, diagnostics and review on fixed samples."""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import zipfile
from dataclasses import asdict
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.handoff_check import verify
from repomind.worker import work_once

from .cases import CASES, Case
from .protocol import ADAPTERS, BASE_URL, MODEL, SCENARIOS, Replay


def oracle_valid(result: dict) -> bool:
    """Semantic controls must distinguish both the unchanged and almost-correct programs."""
    cohorts = {"baseline", "gold", "near_miss"}
    fields = {"visible", "hidden", "visible_failed", "hidden_failed"}
    if not isinstance(result, dict) or set(result) != cohorts:
        return False
    for label, row in result.items():
        if (
            not isinstance(row, dict)
            or set(row) != fields
            or any(type(v) is not int for v in row.values())
        ):
            return False
        if row["visible"] < 1 or row["hidden"] < 3 or row["visible_failed"] != 0:
            return False
        if label == "gold":
            if row["hidden_failed"] != 0:
                return False
        elif not 0 < row["hidden_failed"] <= row["hidden"]:
            return False
    return len({(r["visible"], r["hidden"]) for r in result.values()}) == 1


def dataset_digest() -> str:
    # Report readers can tell when even a private test or distractor changed.
    data = json.dumps(
        [asdict(c) for c in CASES], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _upload(c, case):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in sorted(case.files.items()):
            archive.writestr(path, text)
    return (
        c.post("/api/repos", files={"file": (case.slug + ".zip", buf.getvalue())})
        .raise_for_status()
        .json()
    )


def _patch_label(case: Case, diff: str, scratch: Path) -> str:
    """Independently apply the actual unified diff to temporary data. Never execute that data."""
    if not diff:
        return "none"
    # No user Git config, external work tree, repository discovery or model secrets.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "TMPDIR", "TMP", "TEMP", "LANG"}
    }
    env.update(
        GIT_CEILING_DIRECTORIES=str(scratch.resolve()),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        root = Path(folder)
        for path, source in case.files.items():
            f = root / path
            f.parent.mkdir(exist_ok=True, parents=True)
            f.write_bytes(source.encode())
        applied = subprocess.run(
            ["git", "apply", "--no-index", "--whitespace=nowarn", "-"],
            cwd=root,
            env=env,
            input=diff.encode(),
            capture_output=True,
            timeout=10,
            check=False,
        )
        if applied.returncode:
            return "other"
        actual = {
            p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
        }
        for label, after in (("gold", case.after), ("near_miss", case.near_miss)):
            expected = {name: src.encode() for name, src in case.files.items()}
            expected[case.target] = case.files[case.target].replace(case.before, after, 1).encode()
            if actual == expected:
                return label
    return "other"


def _valid_bundle(blob, case, task):
    try:
        report = verify(
            blob,
            expected={
                "task": task["id"],
                "patch": hashlib.sha256(task["diff"].encode()).hexdigest(),
                "context": task["context_digest"],
            },
        )
    except ValueError:
        return False
    if report["version"] != 2 or report["authenticated"] or report["executed_tests"]:
        return False
    with zipfile.ZipFile(io.BytesIO(blob)) as bundle:
        info = json.loads(bundle.read("verification.json"))
        baseline = {"source/" + p: src.encode() for p, src in case.files.items()}
        patch = task["diff"].encode()
        return (
            bundle.testzip() is None
            and set(bundle.namelist())
            == set(baseline) | {"change.patch", "verification.json", "PR.md", "README.txt"}
            and all(bundle.read(p) == src for p, src in baseline.items())
            and bundle.read("change.patch") == patch
            and info["patch_sha256"] == hashlib.sha256(patch).hexdigest()
            and info["task_id"] == task["id"]
            and info["context"]["digest"] == task["context_digest"]
            and not info["context"]["excluded_paths"]
            and case.target in info["context"]["inventory"]
            and info["usage"] == task["usage"]
            and info["impact"]["roots"] == [case.target]
            and info["review"]["actor"] == "Reviewer"
            and info["review"]["decision"] == "approve"
        )


def _review(c, url, reviewer, task, case, approve, issues):
    if c.get(url + "/handoff").status_code != 409 or c.get(url + "/patch").status_code != 409:
        issues.append("premature_export")
    if task["status"] != "pending_review":
        return False
    decision = "approve" if approve and not issues else "reject"
    reviewed = c.post(
        url + "/review",
        headers=reviewer,
        json={"decision": decision, "comment": "内置合成基准自动决策，不代表人工评审。"},
    )
    if reviewed.status_code != 200:
        issues.append("review")
        return False
    if decision == "reject":
        if reviewed.json()["status"] != "rejected" or c.get(url + "/handoff").status_code != 409:
            issues.append("rejected_export")
        return False
    bundle = c.get(url + "/handoff")
    if (
        reviewed.json()["status"] != "approved"
        or bundle.status_code != 200
        or not _valid_bundle(bundle.content, case, task)
    ):
        issues.append("handoff")
        return False
    return True


def _run(c, cfg, reviewer, repo_id, case, scenario, oracle, scratch):
    expected = SCENARIOS[scenario]
    replay = Replay(case, scenario, cfg.provider)
    request = {"repo_id": repo_id, "prompt": case.prompt, "excluded_paths": []}
    preview = c.post("/api/context/preview", json=request).raise_for_status().json()
    data = dict(**request, mode="remote", context_digest=preview["digest"], confirm_remote=True)
    queued = (
        c.post(
            "/api/tasks",
            json=data,
            headers={
                "Idempotency-Key": f"bench-{case.slug}-{scenario}",
            },
        )
        .raise_for_status()
        .json()
    )
    if not work_once(cfg, c.app.state.sessions, httpx.MockTransport(replay)):
        raise RuntimeError("合成任务未被 Worker 领取")
    url = "/api/tasks/" + queued["id"]
    task = c.get(url).raise_for_status().json()
    trace = c.get(url + "/events").raise_for_status().json()
    events = [r["kind"] for r in trace]
    patch = _patch_label(case, task["diff"], scratch)
    diagnosis = (task["diagnosis"] or {}).get("code")
    issues = list(replay.issues)
    if (
        task["context_digest"] != preview["digest"]
        or c.get(url + "/context", headers=reviewer).json() != preview
    ):
        issues.append("scope_receipt")
    if [r["seq"] for r in trace] != list(range(1, len(trace) + 1)) or events[:3] != [
        "queued",
        "started",
        "retrieval",
    ]:
        issues.append("event_order")
    if (
        replay.calls != expected.calls
        or task["usage"]["calls"] != replay.calls
        or events.count("model") != replay.calls
    ):
        issues.append("call_budget")
    if task["status"] != expected.status or diagnosis != expected.failure:
        issues.append("outcome")
    if "fixture error body" in str(trace) or "fixture error body" in str(task):
        issues.append("unexpected_provider_body")
    if patch != expected.patch:
        issues.append("patch")
    if not events or events[-1] != ("failed" if expected.failure else "ready"):
        issues.append("terminal_event")
    if events.count("repair") != int(scenario == "repair"):
        issues.append("repair_count")
    attempts = 2 if scenario == "repair" else int(expected.failure is None)
    if events.count("proposal") != attempts or events.count("impact") != attempts:
        issues.append("proposal_count")
    if events.count("verification") != attempts:
        issues.append("verification_count")
    if expected.status == "pending_review":
        if [ch["status"] for ch in task["checks"]] != ["passed"] * 3 + ["skipped"]:
            issues.append("static_checks")
    hidden = None
    if oracle is not None:
        if not oracle_valid(oracle):
            issues.append("oracle")
        elif patch in ("gold", "near_miss"):
            hidden = oracle[patch]["hidden_failed"] == 0
    handoff = _review(c, url, reviewer, task, case, expected.patch == "gold", issues)
    rank = next((i for i, ref in enumerate(task["refs"], 1) if ref["path"] == case.target), None)
    return {
        "scenario": scenario,
        "status": task["status"],
        "diagnosis": diagnosis,
        "calls": replay.calls,
        "matched": not issues,
        "issues": issues,
        "events": events,
        "patch": patch,
        "hidden_passed": hidden,
        "handoff": handoff,
        "rank": rank,
    }


def _summary(cases, with_oracle):
    runs = [run for row in cases for run in row["runs"]]
    return {
        "cases": len(cases),
        "runs": len(runs),
        "matched": sum(r["matched"] for r in runs),
        "calls": sum(r["calls"] for r in runs),
        "retrieved_at_3": sum(0 < (row["rank"] or 0) <= 3 for row in cases),
        "repaired": sum(r["scenario"] == "repair" and r["matched"] for r in runs),
        "semantic_misses": sum(
            r["scenario"] == "near_miss"
            and r["status"] == "pending_review"
            and r["hidden_passed"] is False
            for r in runs
        )
        if with_oracle
        else None,
        "handoffs": sum(r["handoff"] for r in runs),
    }


def evaluate(scratch: Path, *, adapter: str = "openai", with_oracle: bool = False):
    """No live mode or model selection: even a fully configured host uses synthetic data only."""
    if adapter not in ADAPTERS:
        raise ValueError("不支持的协议封装")
    if with_oracle and os.getenv("REPOMIND_VERIFY_SAMPLE") != "1":
        raise RuntimeError("启用 Docker 行为验证需设置 REPOMIND_VERIFY_SAMPLE=1")
    scratch.mkdir(parents=True, exist_ok=True)
    fixtures = []
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        dev, reviewer = (secrets.token_hex(24) for _ in range(2))
        cfg = Config(
            database=f"sqlite:///{Path(tmp).resolve().as_posix()}/bench.db",
            demo=False,
            embedded=False,
            provider=adapter,
            base_url=BASE_URL,
            model=MODEL,
            key="fixture-only",
            keys={
                dev: Principal("Benchmark", "Author", "developer"),
                reviewer: Principal("Benchmark", "Reviewer", "reviewer"),
            },
        )
        reviewer_auth = {"Authorization": "Bearer " + reviewer}
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + dev}) as c:
            for case in CASES:
                oracle = None
                if with_oracle:
                    from .oracle import run_oracle

                    oracle = run_oracle(case.slug)
                    if oracle is None:
                        raise RuntimeError("Docker 行为验证未返回结果")
                repo = _upload(c, case)
                runs = [
                    _run(c, cfg, reviewer_auth, repo["id"], case, scenario, oracle, Path(tmp))
                    for scenario in SCENARIOS
                ]
                if len({row["rank"] for row in runs}) != 1:
                    raise RuntimeError("同一快照与需求的检索排名不一致")
                fixtures.append(
                    {
                        "slug": case.slug,
                        "title": case.title,
                        "target": case.target,
                        "rank": runs[0]["rank"],
                        "oracle": oracle,
                        "runs": runs,
                    }
                )

    summary = _summary(fixtures, with_oracle)
    passed = bool(fixtures) and summary["matched"] == summary["runs"]
    return {
        "schema": 1,
        "mode": "fixture",
        "dataset_sha256": dataset_digest(),
        "adapter": adapter,
        "passed": passed,
        "summary": summary,
        "cases": fixtures,
    }
