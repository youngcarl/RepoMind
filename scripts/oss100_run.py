"""Pinned Sol trial. Keep calibration, first pass, and post-failure reruns disjoint."""

import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss50_run as core
from oss50_box import MODEL, atomic, check, sha
from repomind import screening
from repomind.inference_budget import observe

D = core.B.parent / "oss100"
read = core.read


def calibration(previous):
    seed = core.frozen(previous / "manifest.json")
    return [
        (r, c)
        for r, c in core.load_cases(seed)
        if read(previous / c["id"] / "report.json").get("diagnosis") == "provider_truncated"
    ]


def isolated_db(cluster):
    """One private PG container per worker, one fresh database per issue."""
    import secrets

    import psycopg
    from psycopg import sql

    name = "case_" + secrets.token_hex(12)
    dsn = cluster.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.Error:
        raise RuntimeError("database_setup") from None
    return cluster.rsplit("/", 1)[0] + "/" + name


def account(row, records):
    for part, group in ((row["locator"], records[:1]), (row, records[1:])):
        counts = dict(
            calls=len(group),
            reported_calls=sum(r["output"] is not None for r in group),
            input_tokens=sum(r["input"] or 0 for r in group),
            output_tokens=sum(r["output"] or 0 for r in group),
        )
        if "usage" in part and counts != part["usage"]:
            row.update(ok=False, failure="accounting_mismatch")
        part["usage"] = counts
    if any(e["status"] == "model_mismatch" for e in records + row.get("critic_budget", [])):
        row.update(ok=False, failure="model_mismatch")
    elif row["ok"] and (len(records) < 3 or any(e["output"] is None for e in records)):
        row.update(ok=False, failure="missing_receipt")


class DispatchPacer:
    """Throttle only still-unstarted cases, without replaying a charged request.

    Both methods run inside the queue lock. Waiting is done outside that lock
    so an in-flight result can always report an authentication or quota stop.
    """

    def __init__(self):
        self.failures = 0
        self.next_at = 0.0

    def update(self, row, now):
        if interrupted(row):
            self.failures += 1
            if self.failures >= 2:
                self.next_at = now + min(30, 2 ** min(5, self.failures))
        elif row.get("budget") and row["budget"][-1]["status"] == "complete":
            self.failures = 0
            self.next_at = 0.0

    def delay(self, now):
        if now < self.next_at:
            return self.next_at - now
        if self.failures >= 2:
            self.next_at = now + 3.0
        return 0.0


def execute(
    pairs,
    label,
    key,
    workers,
    parent=None,
    parent_results=None,
    *,
    semantic=False,
    screen=False,
    executable=False,
    challenge=False,
    contract=False,
    judge=False,
    policy=False,
    critic=False,
):
    check(not critic or policy, "requires_policy")
    check(not policy or judge, "requires_judge")
    check(not judge or contract, "requires_contract")
    check(not contract or challenge, "requires_challenge")
    check(not challenge or executable, "requires_execution")
    check(not executable or screen, "requires_screen")
    check(not (semantic and screen), "conflicting_profiles")
    if semantic or screen:
        check(
            label == "first" and parent is None and parent_results is None and len(pairs) == 100,
            "require_fresh_hundred",
        )
    check(
        core.URL == core.bench.BASE_URL == "https://api.openai.com/v1"
        and MODEL == "gpt-6.2-sol"
        and key,
        "official_route",
    )
    check(1 <= workers <= 8 and pairs, "empty_batch_or_workers")
    outputs = D / "runs"
    outputs.mkdir(parents=True, exist_ok=True)
    group = Path(tempfile.mkdtemp(dir=outputs, prefix=label + "-"))
    manifest = dict(label=label, model=MODEL, cases=[p for p, _ in pairs])
    if parent:
        manifest["parent_sha256"] = parent
        atomic(group / "parent.json", dict(report_sha256=parent_results))
    atomic(group / "manifest.json", manifest)
    print("batch", group.name, len(pairs), sha((group / "manifest.json").read_bytes()), flush=True)
    stop, lock = threading.Event(), threading.Lock()
    pacer = DispatchPacer()
    queue = iter(pairs)
    rows = {}

    def work():
        with core.bench.live.database() as cluster:
            while not stop.is_set():
                with lock:
                    delay = pacer.delay(time.monotonic())
                    pair = None if stop.is_set() or delay else next(queue, None)
                if delay:
                    stop.wait(min(delay, 1.0))
                    continue
                if pair is None:
                    return
                public, c = pair
                item = c["id"]
                db = isolated_db(cluster)
                records = []
                choices = []
                with observe(records), screening.observe(choices):
                    row = core.one(
                        db,
                        group / item,
                        public,
                        c,
                        key,
                        grounded=True,
                        adaptive=True,
                        refined=label in ("retry", "recovery", "guard"),
                        semantic=semantic,
                        **({"screen": True} if screen else {}),
                        **({"executable": True} if executable else {}),
                        **({"challenge": True} if challenge else {}),
                        **({"critic": True} if critic else {}),
                        **({"policy": True} if policy else {}),
                        **({"judge": True} if judge else {}),
                        **({"contract": True} if contract else {}),
                    )
                account(row, records)
                row["budget"] = records
                if screen:
                    row["screening"] = choices
                if executable:
                    row.setdefault("execution", {})
                if challenge:
                    row.setdefault("challenge", {})
                if critic:
                    row.setdefault("critic", {})
                    row.setdefault("critic_budget", [])
                if policy:
                    row.setdefault("policy_trial", {})
                if judge:
                    row.setdefault("judge", {})
                if contract:
                    row.setdefault("contract", {})
                atomic(group / item / "report.json", row)
                with lock:
                    rows[item] = row
                    pacer.update(row, time.monotonic())
                    print(
                        len(rows),
                        item,
                        row["stage"],
                        row.get("diagnosis"),
                        row.get("failure"),
                        row.get("http"),
                        [(e["stage"], e["status"], e["output"]) for e in records],
                        flush=True,
                    )
                    if row.get("http") in (401, 403, 429) or row.get("failure") in {
                        "model_mismatch",
                        "accounting_mismatch",
                    }:
                        stop.set()

    size = min(workers, len(pairs))
    with ThreadPoolExecutor(max_workers=size) as pool:
        futures = [pool.submit(work) for _ in range(size)]
        for future in futures:
            future.result()
    results = [rows[r["id"]] for r, _ in pairs if r["id"] in rows]
    count = sum(row["ok"] for row in results)
    atomic(
        group / "report.json",
        dict(
            planned=len(pairs),
            attempted=len(rows),
            delivered=count,
            results=results,
            index_policy="bounded_tables_v2",
            **(
                {
                    "profile": "critic-v12"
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
                }
                if screen or semantic
                else {}
            ),
        ),
    )
    print("delivered", count, "attempted", len(rows), "planned", len(pairs), flush=True)
    return len(rows) == len(pairs)


OLD = {s.lower() for s in core.ALLOWED} | {"python/cpython", "pytest-dev/pytest", "django/django"}
SOURCE = "89cdfbab4ab1bd8f5a658bb212d1b63624f4f881"


def fingerprint(text):
    return re.sub(r"[\s\x60]+", "", text).casefold()


def link_nodes(nodes, originals, *, full):
    # Some parametrized names in the dataset stop at the first space. Only
    # permit a one-to-one extension, never silently drop a red node.
    seen = set()
    for name in nodes:
        check("::" in name and not name.startswith("-"), "node")
        choices = (
            [name]
            if name in originals
            else [s for s in originals if "[" in s and name.startswith(s + " ")]
        )
        check(len(choices) == 1 and choices[0] not in seen, "node_map")
        seen.add(choices[0])
    check(not full or len(seen) == len(originals), "changed_red_set")


def verify_origin(c, orig):
    check(
        c["project"] == orig["repo"]
        and c["revision"] == orig["base_commit"]
        and c["id"] == orig["instance_id"]
        and c["question"] == orig["problem_statement"].strip()
        and c["control_sha"] == sha(orig["patch"].encode())
        and c["test_patch_sha"] == sha(orig["test_patch"].encode()),
        "provenance",
    )
    link_nodes(c["fail"], orig["FAIL_TO_PASS"], full=True)
    link_nodes(c["keep"], orig["PASS_TO_PASS"], full=False)
    q = c["question"]
    additions = [
        fingerprint(t[1:])
        for t in orig["patch"].splitlines()
        if t.startswith("+") and not t.startswith("+++") and t[1:].strip()
    ]
    check(
        not re.search(r"diff --git |@@ -|github\.com/[^/]+/[^/]+/(pull|commit)/", q, re.I)
        and (not additions or not all(t in fingerprint(q) for t in additions)),
        "embedded_solution",
    )
    from oss50_report import check_case

    check_case(dict(**c, verified=False, fixture_sha256="0" * 64))
    check(c["project"].lower() not in OLD, "past_repo")


def get_case(item):
    check(re.fullmatch(r"[\w-]+", item, re.ASCII), "invalid_id")
    raw = (D / "cases" / item / "case.json").read_bytes()
    c = json.loads(raw)
    check(c["id"] == item, "invalid_fixture")
    core.controls(c)
    core.box.source(c)
    check(c["wheels"] == core.box.dependencies(c["group"])[1], "dependencies")
    return dict(**{k: c[k] for k in core.FIELDS}, verified=False, fixture_sha256=sha(raw)), c


def validate_cases(rows):
    check(
        len(rows)
        == len({r["id"].casefold() for r in rows})
        == len({fingerprint(r["question"]) for r in rows})
        == 100,
        "expected_unique_hundred",
    )
    check(
        len({r["project"] for r in rows}) >= 5
        and all(r["project"].lower() not in OLD for r in rows),
        "diversity",
    )


def freeze(ids, target):
    check(not target.exists() and read(D / "SWE-rebench.json")["sha"] == SOURCE, "freeze")
    core.box.B = D
    index = read(D / "full-index.json") | read(D / "filtered-index.json")
    data = []
    for item in sorted(ids, key=lambda k: sha(("repomind-100:" + k).encode())):
        row, c = get_case(item)
        verify_origin(c, index[item])
        data.append(row)
    validate_cases(data)
    atomic(target, dict(label="first", model=MODEL, cases=data))
    print("frozen", len(data), sha(target.read_bytes()))


def load_pairs(path, pin, previous=None):
    core.box.B = D
    raw = path.read_bytes()
    check(sha(raw) == pin, "manifest_mismatch")
    doc = json.loads(raw)
    check(doc["label"] == "first" and doc["model"] == MODEL, "wrong_run")
    validate_cases(doc["cases"])
    if previous:
        check((previous / "manifest.json").read_bytes() == raw, "different_parent")
        summary = read(previous / "report.json")
        check(
            summary["planned"] == summary["attempted"] == len(summary["results"]) == 100,
            "incomplete",
        )
    pairs = []
    for i, r in enumerate(doc["cases"]):
        row, c = get_case(r["id"])
        check(row == r, "changed_fixture")
        if previous:
            res = read(previous / r["id"] / "report.json")
            check(
                res == summary["results"][i]
                and res["fixture_sha256"] == row["fixture_sha256"]
                and res["id"] == r["id"]
                and res["model"] == MODEL
                and "elapsed" in res,
                "incomplete_parent",
            )
            if res["ok"]:
                continue
        pairs.append((row, c))
    return pairs


def verify_controls(path, pin):
    """Reconstruct grading overlays from the pinned upstream data; no model calls."""
    pairs = load_pairs(path, pin)
    index = read(D / "full-index.json") | read(D / "filtered-index.json")
    proof = []
    for row, c in pairs:
        source = index[c["id"]]
        verify_origin(c, source)
        _, archive = core.box.source(c)
        check(core.box.patched(archive, source["test_patch"]) == c["test_files"], "test_overlay")
        expected = core.box.patched(archive, source["patch"])
        check(set(expected) == {c["target"]} and c["target"] not in c["test_files"], "target")
        for field in ("baseline", "reference"):
            result = c[field]
            state = core.box.verdict(
                c,
                dict(items=result["outcomes"], code=int(field == "baseline")),
                baseline=field == "baseline",
            )
            check(state == result, "control_verdict")
        proof.append(
            dict(
                id=c["id"], fail=len(c["fail"]), keep=len(c["keep"]), fixture=row["fixture_sha256"]
            )
        )
    atomic(D / "controls.json", dict(source=SOURCE, manifest=pin, validated=proof))
    print(
        "upstream controls verified",
        len(proof),
        "red",
        sum(r["fail"] for r in proof),
        "regressions",
        sum(r["keep"] for r in proof),
    )


def interrupted(row):
    events = row.get("budget", [])
    return bool(
        not row.get("ok")
        and not row.get("http")
        and events
        and events[-1].get("status") == "unconfirmed"
        and (row.get("diagnosis") == "provider_timeout" or row.get("failure") == "ProviderError")
    )


def select_recovery(pairs, first, retry, pin):
    parent = read(retry / "manifest.json")
    check(
        parent["cases"] == [r for r, _ in pairs]
        and parent["model"] == MODEL
        and parent["label"] == "retry"
        and parent["parent_sha256"] == pin
        and read(retry / "parent.json")["report_sha256"]
        == sha((first / "report.json").read_bytes()),
        "different_retry",
    )
    summary = read(retry / "report.json")
    check(
        summary["attempted"] == summary["planned"] == len(summary["results"]) == len(pairs),
        "unfinished_retry",
    )
    result = []
    for (r, c), raw in zip(pairs, summary["results"], strict=True):
        check(
            raw["id"] == r["id"] and raw == read(retry / r["id"] / "report.json"),
            "bad_retry_record",
        )
        if interrupted(raw):
            result.append((r, c))
    check(result, "no_interrupted_calls")
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    modes = ap.add_mutually_exclusive_group(required=True)
    modes.add_argument("--freeze", type=Path, help="JSON array of 100 eligible IDs")
    modes.add_argument("--calibrate", type=Path)
    modes.add_argument("--first", action="store_true")
    modes.add_argument("--verify-controls", action="store_true")
    modes.add_argument("--retry", type=Path)
    ap.add_argument(
        "--recover",
        type=Path,
        help="With --retry FIRST: retry connection failures from the specified retry run only",
    )
    ap.add_argument(
        "--guard",
        action="store_true",
        help="With --retry FIRST: isolated recheck of all first-run Python parsing gate failures",
    )
    ap.add_argument("--manifest", type=Path, default=D / "manifest.json")
    ap.add_argument("--sha256")
    ap.add_argument(
        "--semantic", action="store_true", help="Fresh Sol100 v5 run; never imports prior attempts"
    )
    ap.add_argument(
        "--execute", action="store_true", help="Fresh isolated Sol100 v7 execution trial"
    )
    ap.add_argument(
        "--challenge",
        action="store_true",
        help="Independent agents with mutation and differential checks",
    )
    ap.add_argument(
        "--contract",
        action="store_true",
        help="Independent five-probe cross-module contract trials",
    )
    ap.add_argument(
        "--policy", action="store_true", help="Independent competing requirements and corroboration"
    )
    ap.add_argument(
        "--critic", action="store_true", help="Review and recheck with one independent Patch Critic"
    )
    ap.add_argument("--judge", action="store_true", help="Source-grounded seven-test judge")
    ap.add_argument("--screen", action="store_true", help="Fresh Sol100 v6 screened trial")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--key-file", type=Path)
    args = ap.parse_args()
    if args.critic:
        if args.policy:
            ap.error("--critic requires --first without another profile")
        args.policy = True
    if args.policy:
        if args.judge:
            ap.error("--policy requires --first without another profile")
        args.judge = True
    if args.judge:
        if args.contract:
            ap.error("--judge requires --first without another profile")
        args.contract = True
    if args.contract and (
        not args.first or args.challenge or args.execute or args.screen or args.semantic
    ):
        ap.error("--contract requires --first without another profile")
    if args.challenge and (not args.first or args.execute or args.screen or args.semantic):
        ap.error("--challenge requires --first without another profile")
    if args.execute and (not args.first or args.screen or args.semantic):
        ap.error("--execute requires --first without another profile")
    if args.screen and (not args.first or args.semantic):
        ap.error("--screen requires --first without --semantic")
    if args.semantic and not args.first:
        ap.error("--semantic only supports --first")
    if args.guard and (not args.retry or args.recover):
        ap.error("--guard requires only --retry FIRST")
    if args.recover and not args.retry:
        ap.error("--recover requires --retry FIRST")
    if args.freeze:
        freeze(read(args.freeze), args.manifest)
        return
    if args.verify_controls:
        verify_controls(args.manifest, args.sha256)
        return
    if args.calibrate:
        pairs = calibration(args.calibrate)
        label = "calibration"
    else:
        pairs = load_pairs(args.manifest, args.sha256, args.retry)
        label = "first" if args.first else "retry"
    if args.recover:
        pairs = select_recovery(pairs, args.retry, args.recover, args.sha256)
        label = "recovery"
    if args.guard:
        pairs = [
            (r, c)
            for r, c in pairs
            if read(args.retry / r["id"] / "report.json").get("diagnosis") == "python_syntax"
        ]
        label = "guard"
    parent = args.recover or args.retry
    os.environ.pop("OPENAI_API_KEY1", None)
    key = (
        core.bench.file_key(args.key_file)
        if args.key_file
        else os.environ.pop("OPENAI_API_KEY", "")
    )
    if not execute(
        pairs,
        label,
        key,
        args.workers,
        args.sha256 if args.retry else None,
        sha((parent / "report.json").read_bytes()) if parent else None,
        semantic=args.semantic,
        screen=args.screen or args.execute or args.challenge or args.contract,
        executable=args.execute or args.challenge or args.contract,
        **({"challenge": True} if args.challenge or args.contract else {}),
        **({"critic": True} if args.critic else {}),
        **({"policy": True} if args.policy else {}),
        **({"judge": True} if args.judge else {}),
        **({"contract": True} if args.contract else {}),
    ):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
