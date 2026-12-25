"""Run a locked 50-case suite against the official OpenAI API. No local inference."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss50_box as box
import oss_bench as bench
from oss50_box import MODEL, B, atomic, check, sha
from oss50_bundle import PIN
from repomind.config import Config, Principal
from repomind.source_locator import Locator

FIELDS = (
    "id",
    "project",
    "revision",
    "issue",
    "question",
    "target",
    "sha256",
    "fail",
    "keep",
    "group",
    "control_sha",
    "test_patch_sha",
)
ALLOWED = {"sympy/sympy", "sphinx-doc/sphinx", "pallets/flask", "psf/requests"}
URL = "https://api.openai.com/v1"


def read(path):
    return json.loads(path.read_bytes())


def controls(c):
    failed, kept = c["fail"], c["keep"]
    check(
        failed and kept and len(set(failed + kept)) == len(failed + kept),
        "empty_or_duplicate_checks",
    )
    check(
        c["baseline"]["outcomes"] == dict.fromkeys(failed, "failed") | dict.fromkeys(kept, "passed")
        and c["reference"]["outcomes"] == dict.fromkeys(failed + kept, "passed"),
        "controls",
    )
    return True


def freeze(ids, path):
    check(len(ids) == len(set(ids)) == 50 and not path.exists(), "expected_new_fifty")
    verified = {row["instance_id"] for row in read(B / "hf-index.json")}
    rows = {row["instance_id"]: row for row in read(B / "dataset-index.json")}
    data = []
    for item in ids:
        baseline = rows[item]
        raw = (B / "cases" / item / "case.json").read_bytes()
        c = json.loads(raw)
        controls(c)
        check(
            c["id"] == item
            and c["project"] == baseline["repo"]
            and c["project"] in ALLOWED
            and c["revision"] == baseline["base_commit"]
            and c["control_sha"] == sha(baseline["patch"].encode())
            and c["test_patch_sha"] == sha(baseline["test_patch"].encode()),
            "provenance",
        )
        box.source(c)
        check(c["wheels"] == box.dependencies(c["group"])[1], "dependencies")
        data.append(
            dict(**{k: c[k] for k in FIELDS}, verified=item in verified, fixture_sha256=sha(raw))
        )
    check(len({r["project"] for r in data}) >= 3, "not_diverse")
    check(len({r["question"].strip() for r in data}) == len(data), "duplicate_question")
    atomic(path, dict(model=MODEL, label="first", cases=data))


def load_cases(manifest):
    check(manifest["model"] == MODEL and manifest["label"] in ("first", "retry"), "wrong_trial")
    items = manifest["cases"]
    check(len(items) == len({r["id"] for r in items}) and 0 < len(items) <= 50, "duplicate")
    check(manifest["label"] == "retry" or len(items) == 50, "wrong_denominator")
    result = []
    for row in items:
        item = row["id"]
        check(re.fullmatch(r"[\w-]+", item), "invalid_id")
        raw = (B / "cases" / item / "case.json").read_bytes()
        c = json.loads(raw)
        check(
            sha(raw) == row["fixture_sha256"] and all(row[k] == c[k] for k in FIELDS),
            "different_fixture",
        )
        controls(c)
        box.source(c)
        check(c["wheels"] == box.dependencies(c["group"])[1], "different_dependencies")
        result.append((row, c))
    return result


def frozen(path):
    raw = path.read_bytes()
    check(sha(raw) == PIN, "unrecognized_fifty")
    return json.loads(raw)


def retry_manifest(first):
    seed = frozen(first / "manifest.json")
    check(seed["label"] == "first", "need_original")
    todo = []
    for row, c in load_cases(seed):
        result = read(first / c["id"] / "report.json")
        check(
            result["id"] == row["id"]
            and result["model"] == MODEL
            and result["fixture_sha256"] == row["fixture_sha256"]
            and "elapsed" in result,
            "missing_source",
        )
        if not result["ok"]:
            todo.append(row)
    return dict(
        label="retry",
        model=MODEL,
        cases=todo,
        parent_sha256=sha((first / "manifest.json").read_bytes()),
    )


def initial(public, *, grounded=False):
    return dict(
        **{k: public[k] for k in ("id", "project", "revision", "issue", "fixture_sha256")},
        model=MODEL,
        mode="openai",
        **({"profile": "grounded-v2"} if grounded else {}),
        stage="starting",
        ok=False,
        locator={},
    )


def unsuccessful_path(root, item):
    """A negative hint from the agent's own patch, not from the reference solution."""
    if root is None:
        return None
    folder = root / item
    result = read(folder / "report.json")
    trials = result.get("candidate_checks") or []
    if (
        result.get("ok") is not False
        or result.get("diagnosis") != "test_failed"
        or len(trials) != 2
        or any(t.get("state") != "independent" for t in trials)
    ):
        return None
    path = folder / "candidate.patch"
    if not path.is_file():
        return None
    raw = path.read_bytes()
    check(sha(raw) == trials[-1]["patch"], "invalid_prior_patch")
    from repomind import sandbox

    changed = sandbox.changed_paths(raw.decode("utf8"))
    return changed[0] if len(changed) == 1 else None


def one(
    db,
    folder,
    public,
    c,
    key,
    alternate=False,
    previous_path=None,
    *,
    grounded=False,
    adaptive=False,
    refined=False,
    semantic=False,
    screen=False,
    executable=False,
    challenge=False,
    contract=False,
    judge=False,
    policy=False,
    critic=False,
):
    start = time.monotonic()
    folder.mkdir()
    row = initial(public, grounded=grounded)
    if critic:
        check(policy, "critic_route")
    if policy:
        check(judge, "policy_route")
    if judge:
        check(contract, "judge_route")
    if contract:
        check(challenge, "contract_route")
    if challenge:
        check(executable, "challenge_route")
    if executable:
        check(screen, "executable_route")
    if screen:
        check(adaptive and not semantic and not refined, "screen_route")
    if semantic:
        check(adaptive and not refined, "semantic_route")
    if adaptive:
        check(grounded and not alternate and previous_path is None, "adaptive_route")
        row["profile"] = (
            "critic-v12"
            if critic
            else "policy-v11"
            if policy
            else "judge-v10"
            if judge
            else "contract-v9"
            if contract
            else "challenge-v8"
            if challenge
            else "execute-v7"
            if executable
            else "screen-v6"
            if screen
            else "semantic-v5"
            if semantic
            else "refine-v4"
            if refined
            else "budget-v3"
        )
    item = row["id"]
    dev, reviewer = secrets.token_hex(26), secrets.token_hex(26)
    cfg = Config(
        database=db,
        demo=False,
        embedded=False,
        provider="openai",
        base_url=URL,
        model=MODEL,
        daily_call_limit=3,
        oss_benchmark=True,
        sol_recovery=alternate,
        sol_grounded=grounded,
        sol_legacy=grounded and not adaptive,
        sol_refine=refined,
        sol_semantic=semantic,
        sol_screen=screen,
        sol_execute=executable,
        sol_challenge=challenge,
        sol_contract=contract,
        sol_judge=judge,
        sol_policy=policy,
        sol_critic=critic,
        keys={
            dev: Principal("QA-" + item, "QA-Developer", "developer"),
            reviewer: Principal("QA-" + item, "QA-Reviewer", "reviewer"),
        },
    )
    worker = replace(cfg, keys={}, key=key)
    locator = Locator(worker, row["locator"], alternate=alternate, previous_path=previous_path)
    atomic(folder / "report.json", row)
    try:
        with (
            bench.live.serve(cfg) as url,
            httpx.Client(
                base_url=url + "/api/",
                headers={"Authorization": "Bearer " + dev},
                trust_env=False,
                timeout=90,
            ) as api,
        ):
            row["stage"] = "locating"
            from contextlib import nullcontext

            trial = nullcontext()
            if executable:
                from oss100_behavior import isolated

                trial = isolated(
                    c,
                    row.setdefault("execution", {}),
                    **({"challenge": row.setdefault("challenge", {})} if challenge else {}),
                    **(
                        {
                            "critic": row.setdefault("critic", {}),
                            "critic_budget": row.setdefault("critic_budget", []),
                        }
                        if critic
                        else {}
                    ),
                    **({"policy": row.setdefault("policy_trial", {})} if policy else {}),
                    **({"judge": row.setdefault("judge", {})} if judge else {}),
                    **({"contract": row.setdefault("contract", {})} if contract else {}),
                )
            with trial:
                bench.evaluate(
                    api, url, worker, reviewer, folder, c, row, suite=box, locator=locator
                )
    except Exception as exc:
        code = type(exc).__name__
        if type(exc) is RuntimeError and re.fullmatch(r"[a-z_]{1,60}", str(exc)):
            code = str(exc)
        if isinstance(exc, httpx.HTTPStatusError):
            code += ":" + str(exc.response.status_code)
        match = re.search(r"HTTP (\d{3})", str(exc))
        if match:
            row["http"] = int(match[1])
        row["failure"] = code
    row["elapsed"] = round(time.monotonic() - start, 2)
    atomic(folder / "report.json", row)
    return row


def missing_receipt(row):
    """Only transport failures with an unreported last call; not a second chance at solving."""
    usage = row.get("usage") or {}
    lookup = row.get("locator", {}).get("usage", {})
    return (
        row.get("profile") == "grounded-v2"
        and row.get("ok") is False
        and not row.get("http")
        and not row.get("candidate_checks")
        and "elapsed" in row
        and (
            (
                row.get("diagnosis") == "provider_timeout"
                and 0 <= usage.get("reported_calls", -1) < usage.get("calls", -1)
            )
            or (
                row["stage"] == "locating"
                and row.get("failure") == "ProviderError"
                and lookup.get("calls") == 1
                and lookup.get("reported_calls") == 0
            )
        )
    )


def outage_manifest(first):
    seed = frozen(first / "manifest.json")
    todo = []
    for row in seed["cases"]:
        record = read(first / row["id"] / "report.json")
        check(
            record.get("id") == row["id"]
            and record.get("model") == MODEL
            and record.get("profile") == "grounded-v2"
            and record.get("fixture_sha256") == row["fixture_sha256"]
            and "elapsed" in record,
            "incomplete_grounded_run",
        )
        if missing_receipt(record):
            todo.append(row)
    check(bool(todo), "no_missing_receipts")
    return dict(label="retry", model=MODEL, cases=todo, parent_sha256=PIN)


def run(manifest, key, workers, *, previous=None, grounded=False, outages=None):
    if outages is not None:
        check(
            previous is None and not grounded and manifest == outage_manifest(outages),
            "invalid_outage_recheck",
        )

    check(not grounded or (manifest["label"] == "first" and previous is None), "expected_fresh_run")
    grounded = grounded or outages is not None
    check(
        URL == bench.BASE_URL == "https://api.openai.com/v1" and MODEL == "gpt-6.2-sol" and key,
        "route",
    )
    pairs = load_cases(manifest)
    check(type(workers) is int and 1 <= workers <= 6, "workers")
    outputs = B / "runs"
    outputs.mkdir(parents=True, exist_ok=True)
    group = Path(tempfile.mkdtemp(dir=outputs, prefix=manifest["label"] + "-"))
    atomic(group / "manifest.json", manifest)
    print("batch", group.name, "size", len(pairs), flush=True)
    stop = threading.Event()
    lock = threading.Lock()
    queue = iter(pairs)
    rows = {}

    def process():
        with bench.live.database() as db:
            while not stop.is_set():
                with lock:
                    pair = next(queue, None)
                if pair is None:
                    return
                public, c = pair
                item = c["id"]
                row = one(
                    db,
                    group / item,
                    public,
                    c,
                    key,
                    manifest["label"] == "retry" and outages is None,
                    unsuccessful_path(previous, item),
                    **({"grounded": True} if grounded else {}),
                )
                with lock:
                    rows[item] = row
                    print(
                        len(rows),
                        item,
                        row["stage"],
                        row.get("failure"),
                        row.get("diagnosis"),
                        row.get("http"),
                        flush=True,
                    )
                    if row.get("http") in (401, 403, 429):
                        stop.set()

    with ThreadPoolExecutor(max_workers=min(workers, len(pairs))) as pool:
        futures = [pool.submit(process) for _ in range(min(workers, len(pairs)))]
        for future in futures:
            future.result()
    attempted = len(rows)
    if stop.is_set():
        # Preserve every planned denominator without manufacturing a model call.
        for public, _ in pairs:
            item = public["id"]
            if item not in rows:
                row = initial(public, grounded=grounded)
                row.update(stage="not_attempted", failure="batch_stopped", elapsed=0)
                atomic(group / item / "report.json", row)
                rows[item] = row
    report = dict(
        planned=len(pairs),
        attempted=attempted,
        delivered=sum(x["ok"] for x in rows.values()),
        results=[rows[c["id"]] for _, c in pairs if c["id"] in rows],
    )
    atomic(group / "report.json", report)
    print(
        "delivered", report["delivered"], "attempted", attempted, "planned", len(pairs), flush=True
    )
    return attempted == len(pairs)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path)
    source.add_argument("--retry", type=Path)
    source.add_argument(
        "--outages",
        type=Path,
        help="Separate fresh diagnostic run for pre-candidate transport failures only",
    )
    ap.add_argument(
        "--grounded",
        action="store_true",
        help="Independent fresh 50-case pass with grounded Sol v2",
    )
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--key-file", type=Path)
    args = ap.parse_args()
    data = (
        outage_manifest(args.outages)
        if args.outages
        else (frozen(args.manifest) if args.manifest else retry_manifest(args.retry))
    )
    os.environ.pop("OPENAI_API_KEY1", None)
    load_cases(data)
    value = bench.file_key(args.key_file) if args.key_file else os.environ.pop("OPENAI_API_KEY", "")
    raise SystemExit(
        0
        if run(
            data,
            value,
            args.workers,
            previous=args.retry,
            grounded=args.grounded,
            outages=args.outages,
        )
        else 2
    )
