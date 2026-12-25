"""Run isolated public-repository tasks; never turn reference fixes into model answers."""

from __future__ import annotations

import argparse
import codecs
import io
import os
import re
import secrets
import sys
import tempfile
import time
import zipfile
from dataclasses import replace
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_acceptance as live  # noqa: E402
import oss_sandbox as box  # noqa: E402
from repomind import benchmark_profile, handoff_check, large_repo, materialize  # noqa: E402
from repomind.benchmark_score import score  # noqa: E402
from repomind.config import Config, Principal  # noqa: E402
from repomind.snapshots import digest  # noqa: E402
from repomind.store import open_store  # noqa: E402
from repomind.worker import work_once  # noqa: E402

check = box.check
BASE_URL = "https://api.openai.com/v1"
MODEL = "gpt-4.1-mini"
FOLLOWUP_MODEL = "gpt-4.1"
FOLLOWUP_HINTS = {
    "contract": (
        " First identify the minimal failing branch and one ordinary case that must NOT "
        "change. Map each requirement to its entry points and shared helpers, including "
        "call order, data types and exception inheritance. Preserve unrelated modes by "
        "guarding the fix at the narrowest point. For edits use short unique anchors, "
        "not entire functions. Check that the returned replacements work together."
    ),
    "invariants": (
        " Use an alternative, minimal implementation. Check the specification against "
        "existing source line by line: potential type coercion, prefix boundaries, "
        "mode-specific branches and method dispatch. Prefer the existing shared path "
        "over duplicated logic. Use an anchor of one or two distinctive code lines; "
        "copy punctuation, indentation and quotes exactly. On repair replace ALL edits "
        "against the ORIGINAL, not the previous candidate."
    ),
}
PROMPT_SUFFIX = (
    " Edit one existing implementation file only, not tests. Check boundary conditions, "
    "types, branch precedence, opt-out settings and related entry points. "
    "Prefer tiny exact replacements of unique substrings copied verbatim. "
    "Do not re-declare classes, duplicate existing definitions or rewrite unrelated code. "
    "Use the existing code style. Keep summary and code separate."
)


def file_key(path: Path) -> str:
    """Single explicit credential, not an instruction file or an environment loader."""
    os.environ.pop("OPENAI_API_KEY", None)
    os.environ.pop("OPENAI_API_KEY1", None)
    if BASE_URL != "https://api.openai.com/v1":
        raise SystemExit("Unexpected provider endpoint.")
    try:
        if not path.is_file():
            raise ValueError
        with path.open("rb") as handle:
            data = handle.read(4097)
        if len(data) > 4096:
            raise ValueError
        encoding = (
            "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
        )
        match = re.fullmatch(
            r"(?:OPENAI_API_KEY1?=[ \t]*)?(sk-[A-Za-z0-9_-]{24,256})",
            data.decode(encoding).strip(),
        )
        if not match:
            raise ValueError
        return match[1]
    except (ValueError, OSError):
        raise SystemExit("Invalid key file. Expected one API key; no request sent.") from None


def verifier(case, files, report, folder, *, suite=box):
    """Model sees only a fixed failure category, never the oracle, target or output."""
    history = report.setdefault("candidate_checks", [])

    def check_patch(patch):
        trial = {"patch": box.sha(patch.encode())}
        history.append(trial)
        try:
            result = suite.test(case, suite.full_overlay(case, files, patch))
        except RuntimeError as exc:
            if str(exc) not in ("independent", "upstream", "scope"):
                trial["state"] = "unavailable"
                raise
            trial["state"] = str(exc)
            return trial["state"]
        else:
            trial.update(state="passed", native=result["native"])
            return None
        finally:
            live.save(folder, report)

    return check_patch


def submit(api, folder, case, report, files, query, worker, *, supplied=None, suite=box):
    remote = worker is not None
    if remote:
        preview = api.post("context/preview", json=query).raise_for_status().json()
        report["context"] = preview["digest"]
        report["reserved"] = [
            dict(
                path=w["path"],
                characters=len(w["text"]),
                truncated=w["truncated"],
                **({"intervals": w["parts"]} if "parts" in w else {}),
            )
            for w in preview.get("pinned_windows", [])
        ]
        report["inventory_size"] = len(preview["inventory"])
        data = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
        endpoint = "tasks"
    else:
        external = dict(
            repo_id=query["repo_id"],
            revision=digest(files),
            producer="other",
            prompt=query["prompt"],
            patch=supplied if supplied is not None else box.canonical_reference(case, files),
        )
        preview = api.post("intake/preview", json=external).raise_for_status().json()
        check(
            preview["submittable"],
            "external_intake" if supplied is not None else "reference_intake",
        )
        data = dict(**external, ticket=preview["ticket"])
        endpoint = "intake"
    idem = {"Idempotency-Key": secrets.token_hex(16)}

    def post():
        return api.post(endpoint, json=data, headers=idem).raise_for_status().json()

    task = post()
    tid = task["id"]
    check(post()["id"] == tid, "idempotency")
    path = "tasks/" + tid
    report.update(task=tid, idempotency=True, stage="submission")
    live.save(folder, report)
    if remote:
        eng, sessions = open_store(worker.database)
        try:
            check(
                work_once(
                    worker,
                    sessions,
                    candidate_check=verifier(case, files, report, folder, suite=suite),
                ),
                "worker_empty",
            )
        finally:
            eng.dispose()
        task = api.get(path).raise_for_status().json()
        attempts = api.get(path + "/attempts").raise_for_status().json()["attempts"]
        report.update(
            usage=task["usage"],
            stages=[a["stage"] for a in attempts],
            diagnosis=(task.get("diagnosis") or {}).get("code"),
            source_spans=[sorted({s["path"] for s in a["spans"]}) for a in attempts],
        )
        if worker.sol_grounded and report["diagnosis"] == "edit_invalid":
            from repomind.grounded import CODES

            report["edit_reason"] = next(
                (e["detail"] for e in task["checks"] if e.get("detail") in CODES), "other"
            )
        error = task.get("error") or ""
        status = re.search(r"HTTP (\d{3})", error)
        if status:
            report["http"] = int(status[1])
    check(task["mode"] == ("remote" if remote else "external"), "mode")
    report.update(stage=task["status"], worker_checks=[x["status"] for x in task["checks"]])
    if task["diff"]:
        live.write(folder / "candidate.patch", task["diff"].encode())
    check(task["status"] == "pending_review", "not_reviewable")
    if remote:
        check(2 <= task["usage"]["calls"] <= 3 and len(attempts) == task["usage"]["calls"], "usage")
        proof = api.get(path + "/evidence").raise_for_status().json()
        check(
            proof["status"] == "recorded"
            and proof["patch_sha256"] == box.sha(task["diff"].encode()),
            "evidence",
        )
    else:
        check(task["usage"]["calls"] == 0, "reference_must_not_call_model")
    return path, task


def evaluate(
    api, url, worker, reviewer, folder, case, report, *, supplied=None, suite=box, locator=None
):
    area, src = suite.source(case)
    question = case["question"]
    blob, files, stats = large_repo.select(src, question, router=locator)
    report.update(slice=stats, stage="retrieval")
    repo = api.post("repos", files={"file": (case["id"] + ".zip", blob)}).raise_for_status().json()
    check(repo["revision"] == digest(files), "upload")
    report["base"] = repo["revision"]
    refs = (
        api.get("repos/" + repo["id"] + "/search", params={"q": question}).raise_for_status().json()
    )
    report["retrieval_top3"] = [r["path"] for r in refs[:3]]
    report["hit_at_1"] = bool(refs and refs[0]["path"] == case["target"])
    report["baseline"] = suite.test(case, {})
    # The pin comes from the live search result, never the grading metadata.
    pins = [refs[0]["path"]] if worker and refs else []
    query = dict(
        repo_id=repo["id"],
        prompt=(
            benchmark_profile.make_prompt(question)
            if report.get("profile") == benchmark_profile.PROFILE
            else question + PROMPT_SUFFIX + FOLLOWUP_HINTS.get(report.get("strategy"), "")
        ),
        pinned_paths=pins,
        excluded_paths=[],
    )
    if locator is not None:
        query.update(locator.query(files, question))
    path, task = submit(
        api, folder, case, report, files, query, worker, supplied=supplied, suite=suite
    )
    patch = task["diff"]
    if supplied is not None:
        check(worker is None and patch == supplied, "external_patch_changed")
    report.update(patch=box.sha(patch.encode()), stage="verification")
    if worker:
        trials = report.get("candidate_checks", [])
        check(
            trials and trials[-1]["state"] == "passed" and trials[-1]["patch"] == report["patch"],
            "patch_binding",
        )
    report["policy"] = api.get(path + "/gate").raise_for_status().json()["verdict"]
    check(report["policy"] in ("pass", "review"), "gate")
    check(report["worker_checks"] == ["passed"] * 3 + ["skipped"], "unexpected_checks")
    # A skipped built-in demo runner is NOT a pass. Require the separate checkout run.
    overlay = suite.full_overlay(case, files, patch)
    report["git_apply"] = True
    report["docker"] = suite.test(case, overlay)
    report["behavior_passed"] = True
    report["result"] = digest(materialize.apply_patch(files, patch))
    report["stage"] = "independent_approval"
    live.save(folder, report)
    decision = dict(
        decision="approve",
        comment="Public fixture: automation after independent checkout verification.",
        patch_sha256=report["patch"],
        thread_revision=0,
    )
    check(api.get(path + "/handoff").status_code == 409, "premature")
    check(api.post(path + "/review", json=decision).status_code == 403, "self_review")
    if worker:
        report["browser"] = live.browser(
            url, report["task"], folder, reviewer, verified_oss_patch=report["patch"]
        )
    else:
        api.post(
            path + "/review", json=decision, headers={"Authorization": "Bearer " + reviewer}
        ).raise_for_status()
    approved = api.get(path).raise_for_status().json()
    check(
        approved["status"] == "approved" and approved["review"]["actor"] == "QA-Reviewer",
        "approval",
    )
    report["stage"] = "handoff"
    raw = api.get(path + "/handoff").raise_for_status().content
    if worker:
        check((folder / "review.zip").read_bytes() == raw, "download")
    else:
        live.write(folder / "review.zip", raw)
    check(api.get(path + "/patch").raise_for_status().content == patch.encode(), "exported_patch")
    report["archive"] = box.sha(raw)
    expected = {k: report[k] for k in ("task", "base", "patch", "result", "archive")}
    if worker:
        expected["context"] = report["context"]
    else:
        expected["intake"] = approved["review"]["intake_digest"]
    check_result = handoff_check.verify(raw, expected=expected)
    check(check_result["ok"] and not check_result["executed_tests"], "offline")
    report["verified"] = check_result["expectations"]
    child = (
        api.post(
            path + "/snapshot",
            json=dict(base_revision=report["base"], patch_sha256=report["patch"]),
        )
        .raise_for_status()
        .json()
    )
    check(child["repo"]["revision"] == report["result"], "snapshot")
    report.update(stage="verified", ok=True, derived=True)


def recovery_tasks(folder):
    """Admit only unresolved GPT-5.4 edit truncations from a complete six-case trial."""
    import oss_report

    with zipfile.ZipFile(io.BytesIO(), "w") as evidence:
        trial = oss_report.audit(folder, True, evidence, trial=1)
    oss_report.check_runs([trial])
    return oss_report.recoverable(trial)


def run(
    mode,
    key=None,
    *,
    only=None,
    retry=False,
    strategy=None,
    patch_dir=None,
    matrix_model=None,
    recover=None,
):
    if matrix_model is not None:
        check(
            mode == "openai"
            and retry
            and strategy is None
            and only is None
            and matrix_model in benchmark_profile.MODELS,
            "invalid_matrix_run",
        )
    parents = {}
    if recover is not None:
        check(
            matrix_model == "gpt-5.4" and only is None and mode == "openai" and retry,
            "invalid_recovery",
        )
        parents = recovery_tasks(recover)
        check(parents, "no_truncated_edit")
        only = list(parents)
    check((mode == "external") == (patch_dir is not None), "invalid_patch_mode")
    if only is not None:
        check(
            only and len(set(only)) == len(only) and set(only) <= {c["id"] for c in box.CASES},
            "invalid_selection",
        )
    if strategy is not None:
        check(
            mode == "openai" and retry and only and strategy in FOLLOWUP_HINTS,
            "invalid_followup",
        )
    check(mode in ("reference", "openai", "external"), "unsupported_provider")
    remote = mode == "openai"
    if remote and not key:
        raise SystemExit("Set OPENAI_API_KEY in your environment before requesting inference.")
    outputs = box.CACHE / "results"
    outputs.mkdir(exist_ok=True, parents=True)
    group = Path(tempfile.mkdtemp(dir=outputs, prefix=mode + "-"))
    print("results", group.name, flush=True)
    cases = [c for c in box.CASES if not only or c["id"] in only]
    rows = []
    with live.database() as db:
        for case in cases:
            item = case["id"]
            folder = group / item
            folder.mkdir()
            start = time.monotonic()
            dev, reviewer = secrets.token_hex(26), secrets.token_hex(26)
            cfg = Config(
                database=db,
                demo=False,
                embedded=False,
                provider="openai" if remote else "off",
                base_url=BASE_URL if remote else "",
                model=(matrix_model or (FOLLOWUP_MODEL if strategy else MODEL)) if remote else "",
                daily_call_limit=3,
                oss_benchmark=remote,
                keys={
                    dev: Principal("QA-" + item, "QA-Developer", "developer"),
                    reviewer: Principal("QA-" + item, "QA-Reviewer", "reviewer"),
                },
            )
            worker = replace(cfg, keys={}, key=key) if remote else None
            row = dict(
                id=item,
                project=case["project"],
                issue=case["issue"],
                revision=case["revision"],
                mode=mode,
                model=cfg.model,
                ok=False,
                stage="starting",
            )
            if strategy:
                row["strategy"] = strategy
            if parents:
                row["recovery_of"] = parents[item]
            if matrix_model:
                row.update(
                    profile=benchmark_profile.PROFILE,
                    prompt_sha256=benchmark_profile.profile_digest(case["question"]),
                )
            try:
                with (
                    live.serve(cfg) as url,
                    httpx.Client(
                        base_url=url + "/api/",
                        headers={"Authorization": "Bearer " + dev},
                        trust_env=False,
                        timeout=60,
                    ) as api,
                ):
                    supplied = None
                    if patch_dir is not None:
                        data = (patch_dir / (item + ".patch")).read_bytes()
                        check(0 < len(data) <= 256000, "invalid_patch_size")
                        supplied = data.decode("utf8")
                    evaluate(api, url, worker, reviewer, folder, case, row, supplied=supplied)
            except Exception as exc:
                code = type(exc).__name__
                if type(exc) is RuntimeError and re.fullmatch(r"[a-z_]{1,44}", str(exc)):
                    code = str(exc)
                if isinstance(exc, httpx.HTTPStatusError):
                    code += ":" + str(exc.response.status_code)
                row["failure"] = code
            row["elapsed"] = round(time.monotonic() - start, 2)
            rows.append(row)
            live.save(folder, row)
            print(
                item,
                row["stage"],
                row.get("failure"),
                row.get("http"),
                row.get("diagnosis"),
                row.get("usage"),
                flush=True,
            )
            if row.get("http") in (401, 403, 429) or (matrix_model and row.get("http")):
                break
    delivered = sum(r["ok"] for r in rows)
    repeat = bool(retry or only)
    rates = score(rows, [c["id"] for c in box.CASES], remote=remote, retry=repeat)
    if len(rows) != len(cases):
        rates = {metric: None for metric in rates}
    report = dict(
        mode=mode,
        retry=repeat,
        **rates,
        billing_reported_calls=sum(r.get("usage", {}).get("reported_calls", 0) for r in rows),
        retrieval_hits=sum(r.get("hit_at_1", False) for r in rows),
        model_evaluation=remote,
        planned=len(cases),
        attempted=len(rows),
        delivered=delivered,
        behavior_passed=sum(bool(r.get("behavior_passed")) for r in rows),
        results=rows,
    )
    live.save(group, report)
    print("delivered", report["delivered"], "/", len(cases), "model_evaluation", remote, flush=True)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=["reference", "openai", "external"], required=True)
    ap.add_argument(
        "--patch-dir",
        type=Path,
        help="External only: directory of <case>.patch files. No model calls or model scores.",
    )
    ap.add_argument("--case", choices=[c["id"] for c in box.CASES], action="append")
    ap.add_argument(
        "--retry", action="store_true", help="Label a repeat run separately from the first batch."
    )
    ap.add_argument(
        "--matrix-model",
        choices=benchmark_profile.MODELS,
        help="Full fresh six-task run only. Requires --mode openai --retry.",
    )
    ap.add_argument(
        "--key-file",
        type=Path,
        help="Official OpenAI only: read one key from this file, without persisting it.",
    )
    ap.add_argument(
        "--recover-truncated",
        type=Path,
        help="Separately rerun only truncated edits from a complete GPT-5.4 trial.",
    )
    args = ap.parse_args()
    if args.key_file and args.mode != "openai":
        ap.error("--key-file requires --mode openai")
    value = file_key(args.key_file) if args.key_file else os.environ.pop("OPENAI_API_KEY", None)
    os.environ.pop("OPENAI_API_KEY1", None)
    report = run(
        args.mode,
        value if args.mode == "openai" else None,
        only=args.case,
        retry=args.retry,
        patch_dir=args.patch_dir,
        matrix_model=args.matrix_model,
        recover=args.recover_truncated,
    )
    raise SystemExit(0 if report["delivered"] == report["planned"] else 1)
