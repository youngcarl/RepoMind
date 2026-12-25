"""Pre-register 20 independent test suites, or replay an already scored batch of 100.

The generation process uses only case ids from historical results. Historical
implementations and upstream fixes are opened in a separate, keyless invocation.
"""

import argparse
import json
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss100_contract_calibration as previous
import oss100_report as report
from repomind import context_scope, judged_trials, snapshots, test_judge
from repomind.probe_rank import RED
from repomind.provider import Remote, Selection

run, box, probes = previous.run, previous.box, previous.probes
require, sha = previous.require, previous.sha
R = Path(__file__).resolve().parents[1] / "release"
LABEL = "judge-v10"
POLICY = "policy-v11"
CRITIC = "critic-v12"


def env(c):
    return {k: c[k] for k in ("id", "sha256", "group", "wheels", "bootstrap")}


def collect(c, key, records, *, policy=False, critic=False):
    cfg = run.core.Config(
        demo=False,
        embedded=False,
        provider="openai",
        base_url=run.core.URL,
        model=run.MODEL,
        key=key,
        oss_benchmark=True,
        sol_grounded=True,
        sol_screen=True,
        sol_execute=True,
        sol_challenge=True,
        sol_contract=True,
        sol_judge=True,
        sol_policy=policy,
        sol_critic=critic,
    )
    require(
        cfg.official_sol
        and cfg.base_url == "https://api.openai.com/v1"
        and cfg.model == "gpt-6.2-sol",
        "route",
    )
    locator = run.core.Locator(cfg, {})
    _, src = box.source(c)
    with run.observe(records):
        _, files, _ = run.core.bench.large_repo.select(src, c["question"], router=locator)
        q = locator.query(files, c["question"])
        p = context_scope.prepare(
            files=files,
            revision=snapshots.digest(files),
            repo_id="r",
            workspace="w",
            actor="a",
            provider=cfg.provider,
            model=cfg.model,
            route_id=cfg.route_id,
            excluded_paths=[],
            **q,
        ).preview
        payload = context_scope.planning_payload(q["prompt"], p)
        suite = Remote(cfg, lambda data: None).ask(
            context_scope.plan_template(p), payload, Selection
        )
    require(
        [a["stage"] for a in records] == ["locate", "plan"]
        and all(a["status"] == "complete" and a["output"] is not None for a in records),
        "receipt",
    )
    runner = probes.make_runner(env(c), observe=True)
    trace, challenge, contract, judge = {}, {}, {}, {}
    extra = {}
    session = judged_trials.Session
    if policy:
        from repomind import policy_trials

        session = policy_trials.Session
        extra["policy"] = {}
    trial = session(lambda f, d, t: runner({}, t), trace, challenge, contract, judge, **extra)
    trial.calibrate(
        suite,
        q["prompt"],
        bridges=[w["path"] for w in p.get("bridge_windows", [])],
        evidence=payload["evidence"],
    )
    execution = report.verify_execution(
        trace, [], dict(ok=False), challenge=challenge, contract=contract, judge=judge, **extra
    )
    return dict(execution=execution, challenge=challenge, contract=contract, judge=judge, **extra)


def prepare(folder, key_file, pairs, *, policy=False, critic=False):
    ids = {
        r["id"] for r in run.read(R / "RepoMind-v1.1.63-Calibration.json")["results"] if r["old"]
    }
    cases = [env(c) | {"question": c["question"]} for _, c in pairs if c["id"] in ids]
    require(len(cases) == len(ids) == 20 and not folder.exists(), "need fresh pre-registration")
    folder.mkdir(parents=True)
    key = run.core.bench.file_key(key_file)

    def work(c):
        records = []
        try:
            item = collect(c, key, records, policy=policy, critic=critic)
        except Exception as e:
            # Log only the exception type and innermost code locations, never request data.
            import traceback

            locations = [
                (Path(t.filename).name, t.lineno)
                for t in traceback.extract_tb(e.__traceback__)[-3:]
            ]
            item = dict(error=type(e).__name__, locations=locations)
        item.update(id=c["id"], sha256=c["sha256"], usage=records)
        run.atomic(folder / (c["id"] + ".json"), item)
        print(c["id"], item.get("error", "sealed"), item.get("locations", []), flush=True)
        return item

    first = work(cases[0])
    require("error" not in first, "first suite failed")
    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = [first, *pool.map(work, cases[1:])]
    require(all("error" not in r for r in rows), "incomplete")
    run.atomic(
        folder / "seal.json",
        dict(
            profile=CRITIC if critic else POLICY if policy else LABEL,
            model=run.MODEL,
            manifest=report.PIN,
            digest=sha(json.dumps(rows, sort_keys=True).encode()),
            results=rows,
        ),
    )


def scripts(row):
    width = 10 if "policy" in row else 7
    if not row["execution"]:
        return ("",) * width
    sources = []
    for part in ("execution", "contract", "judge") + (("policy",) if width == 10 else ()):
        for p in row[part]["probes"]:
            source = p["source"]
            require(source is None or sha(source.encode()) == p["sha256"], "probe changed")
            sources.append(source)
    require(len(sources) == width, "suite length")
    return judged_trials.programs(sources)


def replay(row, c, source, old):
    require(row["id"] == c["id"] and row["sha256"] == c["sha256"], "fixture")
    run.verify_origin(c, source)
    _, archive = box.source(c)
    reference = box.patched(archive, source["patch"])
    require(set(reference) == {c["target"]} and c["target"] not in c["test_files"], "scope")
    tests = scripts(row)
    runner = probes.make_runner(env(c), observe=True)

    def check(overlay):
        if not any(tests):
            return ["invalid"] * len(tests)
        states, (_, last) = runner(overlay, tests)
        return test_judge.snapshot_assertion(states, last, row["judge"]["snapshot"])

    result = dict(
        id=c["id"],
        control_sha=c["control_sha"],
        scores=row["judge"].get("scores", [0] * 7),
        baseline=(
            row["execution"]["baseline"] + row["contract"]["baseline"] + row["judge"]["baseline"]
        )
        if row["execution"]
        else ["invalid"] * 7,
        reference=check(reference),
        old=None,
    )
    if "policy" in row:
        result.update(
            scores=row["policy"].get("weights", [0] * 10),
            baseline=result["baseline"] + row["policy"].get("baseline", ["invalid"] * 3),
        )
    if old:
        rounds, patch = old
        path = previous.historical_path(patch, c["test_files"])
        with zipfile.ZipFile(archive) as z:
            raw = z.read(z.namelist()[0].split("/")[0] + "/" + path).decode("utf-8-sig")
        overlay = box.full_overlay(
            c, {path: box.large_repo.mask_comments(raw)}, patch.decode("utf-8")
        )
        result["old"] = dict(rounds=rounds, patch_sha256=sha(patch), states=check(overlay))
    return result


def summarize(rows, *, policy=False):
    sizes = (3, 5, 7, 10) if policy else (3, 5, 7)
    stats = Counter()
    for r in rows:
        ref = r["reference"]
        scores = r["scores"]
        require(len(scores) == len(ref) == sizes[-1], "length")
        stats["references"] += 1
        for n in sizes:
            stats[f"green_{n}"] += int(ref[:n] == ["pass"] * n)
        for w, s in zip(scores, ref, strict=True):
            stats["reference_" + s] += 1
            band = "trusted" if w >= test_judge.TRUST else "other"
            stats[band] += 1
            stats[band + "_pass"] += int(s == "pass")
        if not r["old"]:
            continue
        stats["old_patches"] += 1
        states = r["old"]["states"]
        hits = []
        reverse = []
        for i, (a, b) in enumerate(zip(ref, states, strict=True)):
            if a == "pass" and b in RED:
                hits.append(i)
            if b == "pass" and a in RED:
                reverse.append(i)
            stats["both_pass"] += int(a == b == "pass")
        stats["detected"] += int(bool(hits))
        stats["trusted_detected"] += int(any(scores[i] >= test_judge.TRUST for i in hits))
        stats["assertion_detected"] += int(any(states[i] == "assertion" for i in hits))
        stats["first_five_detected"] += int(any(i < 5 for i in hits))
        stats["detection_pairs"] += len(hits)
        stats["reverse_pairs"] += len(reverse)
        stats["reverse_patches"] += int(bool(reverse))
        stats["net_clean"] += int(bool(hits) and not reverse)
        if policy:
            from repomind import policy_rank

            stats["first_seven_detected"] += int(any(i < 7 for i in hits))
            stats["trusted_reverse"] += int(any(scores[i] >= 60 for i in reverse))

            # Replay both orders, swapping the fallback as well. Test-only votes:
            # never fabricate the static screen or unrecorded control observations.
            def preference(pair, default):
                return policy_rank.decide(
                    pair, scores, r["baseline"], default, default, ["unknown"] * 2
                )[0]

            a, b = [states, ref], [ref, states]
            require(
                all(preference(a, i) == 1 - preference(b, 1 - i) for i in (0, 1)),
                "order dependence",
            )
            stats["preferred_reference"] += int(preference(a, 0) == 1)
            stats["preferred_wrong"] += int(preference(a, 1) == 0)
            stats["abstained"] += int(preference(a, 0) != preference(a, 1))
            continue
        stats["preferred_reference"] += int(
            test_judge.decide([states, ref], scores, r["baseline"], 0) == 1
        )
        stats["preferred_wrong"] += int(
            test_judge.decide([states, ref], scores, r["baseline"], 1) == 0
        )
    return dict(stats)


def evaluate(seal, fresh, out, pairs, *, policy=False, critic=False):
    profile = CRITIC if critic else POLICY if policy else LABEL
    require(not out.exists(), "output exists")
    if seal:
        data = run.read(seal)
        rows = data["results"]
        proof = sha(json.dumps(rows, sort_keys=True).encode())
        require(
            data["profile"] == profile
            and data["model"] == run.MODEL
            and data["manifest"] == report.PIN
            and proof == data["digest"]
            and len(rows) == 20,
            "seal",
        )
    else:
        if critic:
            import oss100_compare_v12 as paired
        elif policy:
            import oss100_compare_v11 as paired
        else:
            import oss100_compare_v10 as paired

        with zipfile.ZipFile(fresh) as z:
            (batch,) = json.loads(z.read("scores.json"))
            rows = batch["results"]
            require(
                batch["profile"] == profile
                and batch["manifest_sha256"] == report.PIN
                and len(rows) == 100
                and batch["label"] == "first",
                "batch",
            )
            proof = batch["report_sha256"]
            for row in rows:
                paired.verify_row(row)
                for name in (
                    ("execution", "contract", "judge")
                    + (("policy",) if policy else ())
                    + (("critic",) if critic else ())
                ):
                    require(
                        json.loads(z.read(f"first/{row['id']}/{name}.json")) == row[name],
                        "mismatch",
                    )
    past = run.read(R / "RepoMind-v1.1.62-Comparison.json")
    require(previous.paired.v6.fingerprint(past) == previous.paired.HISTORY_PIN, "history")
    old = previous.recoverable(past, R / "RepoMind-v1.1.62-Sol100.zip")
    mapping = {c["id"]: c for _, c in pairs}
    require(
        len(old) == 20 and [r["id"] for r in rows] == [k for k in mapping if not seal or k in old],
        "identity",
    )
    index = run.read(run.D / "full-index.json") | run.read(run.D / "filtered-index.json")

    def one(row):
        k = row["id"]
        return replay(row, mapping[k], index[k], old.get(k))

    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for r in pool.map(one, rows):
            results.append(r)
            if len(results) % 10 == 0:
                print("calibrated", len(results), flush=True)
    summary = summarize(results, policy=policy)
    require(summary["old_patches"] == 20, "partial replay")
    doc = dict(
        label="pre_registered" if seal else "post_score_only",
        proof=proof,
        model=run.MODEL,
        manifest=report.PIN,
        summary=summary,
        results=results,
    )
    if policy:
        doc["profile"] = profile
    if seal:
        doc["sealed"] = rows
    run.atomic(out, doc)
    print(summary)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("prepare", "seal", "fresh"):
        mode.add_argument("--" + name, type=Path)
    parser.add_argument("--critic", action="store_true")
    parser.add_argument("--policy", action="store_true")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.critic:
        args.policy = True
    pairs = run.load_pairs(run.D / "manifest.json", report.PIN)
    if args.prepare:
        require(args.key_file and not args.out, "prepare requires key file")
        prepare(args.prepare, args.key_file, pairs, policy=args.policy, critic=args.critic)
    else:
        require(args.out and not args.key_file, "keyless evaluation")
        evaluate(args.seal, args.fresh, args.out, pairs, policy=args.policy, critic=args.critic)


if __name__ == "__main__":
    main()
