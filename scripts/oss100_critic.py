"""Post-edit review against a mixed, unlabeled historical cohort; not part of Sol100 scoring."""

import argparse
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oss100_judge_calibration as cal
from repomind import patch_critic, provider

R, run, box, probes, report, require, sha = (
    cal.R,
    cal.run,
    cal.box,
    cal.probes,
    cal.report,
    cal.require,
    cal.sha,
)


def inputs():
    pairs = run.load_pairs(run.D / "manifest.json", report.PIN)
    old = cal.previous.recoverable(
        run.read(R / "RepoMind-v1.1.62-Comparison.json"), R / "RepoMind-v1.1.62-Sol100.zip"
    )
    (previous,) = run.read(R / "RepoMind-v1.1.64-Sol100.json")
    controls = {
        r["id"]: r["patch"]
        for r in [r for r in previous["results"] if r["ok"] and r["id"] not in old][:10]
    }
    require(len(old) == 20 and len(controls) == 10, "fixed review set")
    result = []
    with zipfile.ZipFile(R / "RepoMind-v1.1.64-Sol100.zip") as z:
        for _, c in pairs:
            k = c["id"]
            if k in old:
                patch = old[k][1]
            elif k in controls:
                patch = z.read(f"first/{k}/candidate.patch")
                require(sha(patch) == controls[k], "control")
            else:
                continue
            path = cal.previous.historical_path(patch, c["test_files"])
            _, archive = box.source(c)
            with zipfile.ZipFile(archive) as src:
                raw = src.read(src.namelist()[0].partition("/")[0] + "/" + path).decode("utf-8-sig")
            result.append(
                (
                    c,
                    "old" if k in old else "control",
                    patch,
                    path,
                    box.large_repo.mask_comments(raw),
                )
            )
    require(len(result) == 30, "cohort")
    return result


def generate(data, key_file, folder):
    require(not folder.exists(), "fresh directory required")
    jobs = [
        (c["id"], sha(p), patch_critic.payload(c["question"], path, raw, p.decode()))
        for c, _, p, path, raw in data
    ]
    folder.mkdir(parents=True)
    cfg = run.core.Config(
        demo=False,
        embedded=False,
        provider="openai",
        base_url=run.core.URL,
        model=run.MODEL,
        key=run.core.bench.file_key(key_file),
        oss_benchmark=True,
        sol_grounded=True,
        sol_screen=True,
        sol_execute=True,
        sol_challenge=True,
        sol_contract=True,
        sol_judge=True,
        sol_policy=True,
    )
    require(cfg.official_sol, "official route")

    def one(job):
        k, digest, payload = job
        usage = []
        try:
            with run.observe(usage):
                response = provider.Remote(cfg, lambda data: None).ask(
                    provider.BOUNDARY + patch_critic.PROMPT, payload, patch_critic.Critique
                )
            require(
                len(usage) == 1
                and usage[0]["status"] == "complete"
                and usage[0]["output"] is not None,
                "receipt",
            )
            probes = patch_critic.seal(response)
            result = dict(
                id=k,
                patch_sha256=digest,
                probes=probes,
                usage={key: usage[0][key] for key in ("input", "output")},
            )
        except Exception as exc:
            print(k, type(exc).__name__, [s["status"] for s in usage], flush=True)
            return None
        run.atomic(folder / (k + ".json"), result)
        print("sealed", k, flush=True)
        return result

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(one, jobs))
    require(all(rows), "incomplete")
    run.atomic(folder / "seal.json", rows)


def replay(data, seal, out):
    require(not out.exists(), "fresh output required")
    rows = run.read(seal)
    require(len(rows) == 30, "seal count")
    index = run.read(run.D / "full-index.json") | run.read(run.D / "filtered-index.json")

    def one(pair):
        item, row = pair
        c, label, patch, path, raw = item
        require(row["id"] == c["id"] and row["patch_sha256"] == sha(patch), "pair")
        tests = patch_critic.programs(row["probes"])
        k = c["id"]
        run.verify_origin(c, index[k])
        _, archive = box.source(c)
        target = box.full_overlay(c, {path: raw}, patch.decode())
        reference = box.patched(archive, index[k]["patch"])
        require(set(reference) == {c["target"]} and c["target"] not in c["test_files"], "scope")
        runner = probes.make_runner(cal.env(c))
        return dict(
            **row,
            kind=label,
            baseline=runner({}, tests),
            repeat=runner({}, tests),
            candidate=runner(target, tests),
            reference=runner(reference, tests),
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        result = []
        for row in pool.map(one, zip(data, rows, strict=True)):
            result.append(row)
            if len(result) % 10 == 0:
                print("paired", len(result), flush=True)
    run.atomic(
        out,
        dict(model=run.MODEL, label="separate_patch_review", manifest=report.PIN, results=result),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--seal", type=Path)
    ap.add_argument("--key-file", type=Path)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if args.prepare:
        require(args.key_file and not args.out, "key required")
        generate(inputs(), args.key_file, args.prepare)
    else:
        require(args.out and not args.key_file, "keyless replay")
        replay(inputs(), args.seal, args.out)
