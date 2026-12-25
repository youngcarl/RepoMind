"""Independent, offline checks. Never used to select issues or choose retries.

python -B scripts/oss50_holdout.py lock
python -B scripts/oss50_holdout.py baseline --workers 2
python -B scripts/oss50_holdout.py run FIRST_DIR [--retry RETRY_DIR] [--workers 2]

Run again to fill missing completed deliveries. Add --fresh to ignore receipts.
Original main scores, prompts, runs and fixtures are read-only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss50_box as box
from oss50_bundle import PIN

PUBLISHED = Path(__file__).resolve().parent / "oss_cases" / "sol50_holdout.json"
BASE = box.B
OUT = BASE / "holdout"
INDEX = "f7f1396965cde9e7cd758a5062c4a198853d032aa22f468a041e66fd4cd5f9bb"
LOCKED = "ee33e87aae52bb1ed7019cb7532c7750086fd204e8b64124dca55788896be974"
RULE = "same-file/exclude-project-main/sha256(id+NUL+node)/first5/v1"
STATUSES = {"passed", "failed", "error", "skipped"}


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(obj):
    return box.sha(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def original_nodes(row):
    return set(row["fail"] + row["keep"])


def choose(cases, upstream):
    """Independent of case outcomes and candidate availability, including ties."""
    used = {(c["project"], n) for c in cases for n in original_nodes(c)}
    result = {}
    for c in cases:
        key = c["id"]
        files = {n.partition("::")[0] for n in original_nodes(c)}
        candidates = set()
        for n in upstream[key]:
            if c["project"] == "sympy/sympy" and re.fullmatch(r"test_\w+", n):
                if len(files) != 1:
                    continue
                n = next(iter(files)) + "::" + n
            path, _, test = n.partition("::")
            if (
                path in files
                and (c["project"], n) not in used
                and re.fullmatch(r"(?:\w+::)*test\w+(?:\[.*\])?", test)
                and test.count("[") == test.count("]")
                and n.isprintable()
            ):
                candidates.add(n)
        result[key] = sorted(candidates, key=lambda n: (box.sha((key + "\0" + n).encode()), n))[:5]
    return result


def lock(audit_index=False):
    raw = (BASE / "manifest.json").read_bytes()
    box.check(box.sha(raw) == PIN, "manifest_changed")
    cases = json.loads(raw)["cases"]
    path = OUT / "selection.json"
    saved = json.loads(PUBLISHED.read_bytes())
    plan = saved["plan"]
    box.check(
        digest(plan) == LOCKED
        and plan["rule"] == RULE
        and plan["manifest_sha256"] == PIN
        and plan["dataset_sha256"] == INDEX
        and saved["locked_at"] == "2026-12-25T04:31:21+00:00",
        "selection_changed",
    )
    nodes = plan["nodes"]
    if audit_index:
        data = (BASE / "dataset-index.json").read_bytes()
        box.check(box.sha(data) == INDEX, "dataset_changed")
        # Only the two public metadata fields are decoded, not the reference diffs.
        field = re.compile(rb'"(instance_id|PASS_TO_PASS)"\s*:\s*("(?:\\.|[^"\\])*")')
        values = [json.loads(match[2]) for match in field.finditer(data)]
        upstream = {
            key: json.loads(raw) for key, raw in zip(values[::2], values[1::2], strict=True)
        }
        box.check(choose(cases, upstream) == nodes, "changed_selector")
    if not path.exists():
        box.atomic(path, saved)
    box.check(json.loads(path.read_bytes()) == saved, "local_selection_changed")
    print(
        "locked",
        saved["locked_at"],
        "sha256",
        digest(plan),
        "cases",
        len(nodes),
        "with_nodes",
        sum(map(bool, nodes.values())),
        "nodes",
        sum(map(len, nodes.values())),
        flush=True,
    )
    return cases, nodes, digest(plan)


def fixture(row):
    path = BASE / "cases" / row["id"] / "case.json"
    raw = path.read_bytes()
    box.check(box.sha(raw) == row["fixture_sha256"], "fixture_changed")
    c = json.loads(raw)
    box.check(
        all(c[k] == row[k] for k in ("id", "revision", "group", "sha256", "fail", "keep")),
        "identity",
    )
    box.source(c)
    box.check(box.dependencies(c["group"])[1] == c["wheels"], "wheels_changed")
    return c


def exact(raw, nodes):
    if not isinstance(raw, dict) or set(raw) != {"code", "items"}:
        return False
    code, items = raw["code"], raw["items"]
    if not (
        type(code) is int
        and isinstance(items, dict)
        and set(items) == set(nodes)
        and all(isinstance(s, str) and s in STATUSES for s in items.values())
    ):
        return False
    return code == int(any(s in {"failed", "error"} for s in items.values()))


def measure(folder, row, c, nodes, overlay, plan_sha, fresh, **extra):
    """Persist evidence, not booleans. Incomplete/error receipts must be measured again."""
    context = dict(
        id=row["id"],
        manifest_sha256=PIN,
        fixture_sha256=row["fixture_sha256"],
        selection_sha256=plan_sha,
        evaluator_sha256=box.sha(Path(box.__file__).read_bytes()),
        nodes=nodes,
        **extra,
    )
    path = folder / (row["id"] + ".json")
    if not fresh and path.is_file():
        try:
            prior = json.loads(path.read_bytes())
            raw = prior["outcome"]
            if (
                prior["context"] == context
                and prior["receipt"] == digest([context, raw])
                and (exact(raw, nodes) or raw == {"code": 4, "items": {}})
            ):
                return raw
        except (ValueError, KeyError, TypeError):
            pass
    started = now()
    try:
        output = box.execute(dict(c, fail=[], keep=nodes), overlay)
        raw = dict(
            code=output["code"],
            items={n: s for n, s in output["items"].items() if n in nodes and s in STATUSES},
        )
        if set(raw["items"]) != set(output["items"]):
            raw["code"] = None
    except (RuntimeError, OSError, ValueError, KeyError, TypeError):
        raw = dict(code=None, items={})
    box.atomic(
        path,
        dict(
            context=context,
            started=started,
            finished=now(),
            outcome=raw,
            receipt=digest([context, raw]),
        ),
    )
    return raw


def baseline(row, nodes, plan_sha, fresh):
    key = row["id"]
    if not nodes:
        return dict(id=key, selected=[], healthy=[], status="no_nodes")
    c = fixture(row)
    active = nodes
    # If a test fails or is skipped, rerun just the surviving group on pristine source.
    # Never add replacement nodes. Only an exact all-pass run grants eligibility.
    for trial in range(len(nodes)):
        raw = measure(
            OUT / "baseline" / str(trial), row, c, active, {}, plan_sha, fresh, phase="baseline"
        )
        if not exact(raw, active):
            return dict(id=key, selected=nodes, healthy=[], status="unmeasurable")
        ok = [n for n in active if raw["items"][n] == "passed"]
        if ok == active:
            return dict(
                id=key, selected=nodes, healthy=ok, status="healthy" if ok == nodes else "partial"
            )
        if not ok:
            break
        active = ok
    return dict(id=key, selected=nodes, healthy=[], status="unhealthy")


def controls(pool, cases, nodes, plan_sha, fresh):
    items = list(pool.map(lambda r: baseline(r, nodes[r["id"]], plan_sha, fresh), cases))
    healthy = {v["id"]: v["healthy"] for v in items}
    record = dict(
        manifest_sha256=PIN,
        selection_sha256=plan_sha,
        cases=items,
        healthy_cases=sum(map(bool, healthy.values())),
        healthy_nodes=sum(map(len, healthy.values())),
    )
    box.atomic(OUT / "baseline.json", record)
    print(
        "controls", record["healthy_cases"], "cases", record["healthy_nodes"], "nodes", flush=True
    )
    return healthy


def inputs(directory, cases, phase):
    folder = directory.resolve(strict=True)
    box.check(
        folder.parent == (BASE / "runs").resolve() and not directory.is_symlink(), "run_directory"
    )
    raw = (folder / "manifest.json").read_bytes()
    if phase == "first":
        box.check(box.sha(raw) == PIN, "first_manifest")
        return folder, {r["id"] for r in cases}
    seed = json.loads(raw)
    ids = {r["id"] for r in seed["cases"]}
    box.check(
        seed["label"] == "retry"
        and seed["model"] == box.MODEL
        and seed["parent_sha256"] == PIN
        and ids
        and seed["cases"] == [r for r in cases if r["id"] in ids],
        "retry_manifest",
    )
    return folder, ids


def checkout(c, patch):
    import zipfile

    from repomind import sandbox

    changed = sandbox.changed_paths(patch)
    box.check(len(changed) == 1, "scope")
    path = box.safe(changed[0])
    with zipfile.ZipFile(box.source(c)[1]) as z:
        text = z.read(z.namelist()[0].split("/")[0] + "/" + path).decode("utf-8-sig")
    visible = box.large_repo.mask_comments(text)
    box.check(visible is not None, "bad_checkout")
    return box.full_overlay(c, {path: visible}, patch)


def delivery(root, row):
    """Verify the original report and delivery archive against the actual candidate bytes."""
    import oss50_report as report

    box.check(not root.is_symlink() and not root.is_junction(), "case_directory")
    path = root / "report.json"
    if not path.is_file():
        return "pending", None
    raw = report.read(path)
    if "elapsed" not in raw:
        return "pending", None
    box.check(
        all(raw.get(k) == row[k] for k in report.IDENTITY)
        and raw.get("model") == box.MODEL
        and raw.get("mode") == "openai"
        and type(raw.get("ok")) is bool,
        "report_identity",
    )
    if not raw["ok"]:
        return "not_delivered", None
    patch = report.blob(root / "candidate.patch", 256000)
    box.check(
        raw.get("behavior_passed") is True and box.sha(patch) == raw["patch"], "patch_mismatch"
    )
    report.check_behavior(raw, row)
    report.handoff(raw, root, patch)
    return "delivered", patch


def candidate(row, healthy, plan_sha, batches, fresh):
    key = row["id"]
    summary = dict(id=key, eligible=len(healthy))
    for phase, (folder, ids) in batches:
        if key not in ids:
            continue
        summary["phase"] = phase
        try:
            status, patch = delivery(folder / key, row)
            if status == "not_delivered":
                continue
            if status != "delivered":
                return dict(summary, status=status)
            sha = box.sha(patch)
            summary["patch_sha256"] = sha
            if not healthy:
                return dict(summary, status="no_healthy_nodes")
            c = fixture(row)
            overlay = checkout(c, patch.decode())
            raw = measure(
                OUT / "candidates" / folder.name,
                row,
                c,
                healthy,
                overlay,
                plan_sha,
                fresh,
                phase=phase,
                patch_sha256=sha,
                overlay_sha256=digest(overlay),
                run_sha256=box.sha((folder / "manifest.json").read_bytes()),
            )
            if not exact(raw, healthy):
                return dict(summary, status="unmeasurable")
            counts = {s: list(raw["items"].values()).count(s) for s in sorted(STATUSES)}
            status = (
                "passed"
                if counts["passed"] == len(healthy)
                else ("regression" if counts["failed"] else "incomplete")
            )
            return dict(summary, status=status, counts=counts)
        except (ValueError, RuntimeError, KeyError, TypeError, OSError) as exc:
            # No report text, patch content or execution logs in the aggregate.
            return dict(summary, status="invalid", error=type(exc).__name__)
    return dict(summary, status="not_delivered")


def evaluate(pool, cases, healthy, plan_sha, args):
    from collections import Counter

    batches = [("first", inputs(args.first, cases, "first"))]
    if args.retry:
        batches.append(("retry", inputs(args.retry, cases, "retry")))
    items = list(
        pool.map(
            lambda r: candidate(r, healthy[r["id"]], plan_sha, batches, args.fresh),
            cases[: args.through],
        )
    )
    items.extend(dict(id=r["id"], status="deferred") for r in cases[args.through :])
    statuses = Counter(v["status"] for v in items)
    counts = Counter()
    for v in items:
        counts.update(v.get("counts", {}))
    record = dict(
        manifest_sha256=PIN,
        selection_sha256=plan_sha,
        updated_at=now(),
        runs=[folder.name for _, (folder, _) in batches],
        statuses=dict(statuses),
        counts=dict(counts),
        cases=items,
    )
    box.atomic(OUT / "summary.json", record)
    print("candidate statuses", dict(statuses), "node outcomes", dict(counts), flush=True)


def main():
    global OUT
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=["lock", "baseline", "run"])
    parser.add_argument("first", type=Path, nargs="?")
    parser.add_argument("--retry", type=Path)
    parser.add_argument("--workers", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--through", type=int, default=50, help="Check a fixed prefix of the manifest (1..50)"
    )
    parser.add_argument(
        "--audit-index",
        action="store_true",
        help="Optional provenance check against dataset-index.json",
    )
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument(
        "--output-name",
        help="Isolated sibling of the original holdout folder; must start with holdout-",
    )
    args = parser.parse_args()
    if args.output_name:
        if not re.fullmatch(r"holdout-[a-zA-Z0-9_-]{1,64}", args.output_name):
            parser.error("invalid holdout name")
        OUT = BASE / args.output_name
    if not 1 <= args.through <= 50:
        parser.error("through must be in [1,50]")
    if args.action == "run" and not args.first:
        parser.error("run requires FIRST_DIR")
    cases, nodes, plan_sha = lock(args.audit_index)
    if args.action == "lock":
        return
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        healthy = controls(pool, cases, nodes, plan_sha, args.fresh)
        if args.action == "run":
            evaluate(pool, cases, healthy, plan_sha, args)


if __name__ == "__main__":
    main()
