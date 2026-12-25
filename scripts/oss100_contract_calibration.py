"""Post-score only: run sealed v9 probes against reference and recoverable old errors.

Nothing is supplied to the solver. Never feed back a grade, change a winner, or
execute generated Python outside the same restricted, network-free probe box.
"""

import argparse
import json
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss100_compare_v9 as paired
import oss100_probe_box as probes
import oss100_run as run
from repomind.contract_rules import fingerprint
from repomind.probe_rank import RED
from repomind.sandbox import changed_paths

box = run.core.box
require = paired.require
sha = run.sha


def scripts(row):
    if not row["execution"]:
        return ("",) * 5
    seen = set()
    checks = []
    for i, p in enumerate(row["execution"]["probes"] + row["contract"]["probes"]):
        source = p["source"]
        if source is None:
            checks.append("")
            continue
        require(sha(source.encode()) == p["sha256"], "probe digest")
        shape = fingerprint(source)
        checks.append(source if i < 3 or (shape and shape not in seen) else "")
        if shape:
            seen.add(shape)
    require(len(checks) == 5, "probe count")
    return tuple(checks)


def recoverable(old, proof):
    """Bind a saved file to individual rounds. Never substitute an earlier or later patch."""
    result = {}
    with zipfile.ZipFile(proof) as z:
        require(len(z.namelist()) == len(set(z.namelist())), "duplicate old proof entries")
        require(
            paired.v6.fingerprint(json.loads(z.read("scores.json"))) == paired.OLD_PIN, "old scores"
        )
        for row in old["results"]:
            rel = f"first/{row['id']}/candidate.patch"
            if rel not in z.namelist():
                continue
            require(0 < z.getinfo(rel).file_size <= 256000, "old patch size")
            raw = z.read(rel)
            turns = row["execution"].get("rounds", [])
            hits = []
            for i, grade in enumerate(row.get("grades", ())):
                turn = turns[i]
                winner = turn["selected"]
                if (
                    grade in ("upstream", "independent")
                    and turn["results"][winner] == ["pass"] * 3
                    and turn["hashes"][winner] == sha(raw)
                ):
                    hits.append(i + 1)
            if hits:
                result[row["id"]] = (hits, raw)
    return result


def historical_path(patch, excluded):
    paths = changed_paths(patch.decode("utf-8"))
    require(
        len(paths) == 1 and paths[0].endswith(".py") and paths[0] not in excluded,
        "historical scope",
    )
    return box.safe(paths[0])


def inspect(row, c, source, prior):
    run.verify_origin(c, source)
    _, archive = box.source(c)
    require(
        row["id"] == c["id"]
        and row["sha256"] == c["sha256"]
        and row["control_sha"] == sha(source["patch"].encode()),
        "fixture",
    )
    reference = box.patched(archive, source["patch"])
    path = c["target"]
    require(set(reference) == {path} and path not in c["test_files"], "reference scope")
    runner = probes.make_runner(
        {k: c[k] for k in ("id", "sha256", "group", "wheels", "bootstrap")}, observe=True
    )
    tests = scripts(row)
    states, _ = runner(reference, tests)
    r = dict(id=c["id"], control_sha=c["control_sha"], reference=states, old=None)
    if prior:
        rounds, patch = prior
        # A historically wrong fix can legitimately edit a different implementation.
        path = historical_path(patch, c["test_files"])
        with zipfile.ZipFile(archive) as z:
            raw = z.read(z.namelist()[0].split("/")[0] + "/" + path).decode("utf-8-sig")
        files = {path: box.large_repo.mask_comments(raw)}
        # Never apply a historical edit to the wrong file.
        try:
            overlay = box.full_overlay(c, files, patch.decode("utf-8"))
        except (KeyError, RuntimeError, ValueError):
            r["unapplied"] = rounds
        else:
            verdicts, _ = runner(overlay, tests)
            r["old"] = dict(rounds=rounds, patch_sha256=sha(patch), states=verdicts)
    return r


def summarize(rows):
    stats = Counter()
    for r in rows:
        reference = r["reference"]
        require(len(reference) == 5, "reference count")
        stats["references"] += 1
        stats["all_five_pass"] += int(all(s == "pass" for s in reference))
        stats["first_three_pass"] += int(all(s == "pass" for s in reference[:3]))
        for s in reference:
            stats["reference_" + s] += 1
        if not r["old"]:
            continue
        stats["old_patches"] += 1
        stats["old_rounds"] += len(r["old"]["rounds"])
        old = r["old"]["states"]
        matches = [
            n
            for n, (a, b) in enumerate(zip(reference, old, strict=True))
            if a == "pass" and b in RED
        ]
        stats["detected"] += int(bool(matches))
        stats["detected_by_original_three"] += int(any(n < 3 for n in matches))
        stats["extra_only"] += int(bool(matches) and min(matches) >= 3)
        stats["undistinguished_all_green"] += int(all(s == "pass" for s in old))
        stats["detection_by_assertion"] += int(any(old[n] == "assertion" for n in matches))
    return dict(stats)


def calibrate(history, old_proof, fresh, out):
    require(not out.exists(), "output exists")
    past = run.read(history)
    require(paired.v6.fingerprint(past) == paired.HISTORY_PIN, "history changed")
    old = recoverable(past, old_proof)
    with zipfile.ZipFile(fresh) as z:
        (batch,) = json.loads(z.read("scores.json"))
        require(
            batch["profile"] == paired.PROFILE and batch["manifest_sha256"] == paired.report.PIN,
            "wrong profile",
        )
        require(
            len(batch["results"]) == 100 and batch["label"] == "first", "only after full first run"
        )
        for row in batch["results"]:
            paired.verify_row(row)
            for k in ("execution", "contract"):
                require(
                    json.loads(z.read(f"first/{row['id']}/{k}.json")) == row[k], "mismatched suite"
                )
    pairs = run.load_pairs(run.D / "manifest.json", paired.report.PIN)
    originals = run.read(run.D / "full-index.json") | run.read(run.D / "filtered-index.json")

    def run_case(pair):
        row, (identity, c) = pair
        require(
            row["id"] == identity["id"] and row["fixture_sha256"] == identity["fixture_sha256"],
            "different snapshot",
        )
        return inspect(row, c, originals[c["id"]], old.get(c["id"]))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = []
        for row in pool.map(run_case, zip(batch["results"], pairs, strict=True)):
            results.append(row)
            if len(results) % 20 == 0:
                print("calibrated", len(results), flush=True)
    stats = summarize(results)
    require(stats.get("old_patches", 0) == len(old), "incomplete old patch replay")
    run.atomic(
        out,
        dict(
            label="post_score_only",
            report_sha256=batch["report_sha256"],
            history=paired.HISTORY_PIN,
            summary=stats,
            results=results,
        ),
    )
    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("history", "old_proof", "fresh", "out"):
        parser.add_argument(name, type=Path)
    calibrate(**vars(parser.parse_args()))
