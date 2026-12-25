"""One separate fresh task only for unconfirmed transport or missing test verdicts.

Never patch, merge into or overwrite the first run. No HTTP errors or known failures.
"""

import argparse
import os
import sys
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss100_report as report
import oss100_run as run
from oss50_box import MODEL, atomic, check, sha
from repomind import screening
from repomind.inference_budget import observe


def disrupted(row):
    if (
        row.get("ok") is not False
        or row.get("profile")
        not in (
            "screen-v6",
            "execute-v7",
            "challenge-v8",
            "contract-v9",
            "judge-v10",
            "policy-v11",
            "critic-v12",
        )
        or row.get("http")
    ):
        return False
    trials = row.get("candidate_checks", [])
    if any(t.get("state") == "passed" for t in trials):
        return False
    # A dropped local response before task submission has no competing score.
    # This can only create a separate supplement, never replace a first run.
    if (
        row.get("profile") in ("policy-v11", "critic-v12")
        and row.get("stage") == "retrieval"
        and row.get("failure") in ("ReadError", "ReadTimeout")
        and not row.get("task")
        and not trials
        and not row.get("patch")
        and [(e.get("stage"), e.get("status")) for e in row.get("budget", ())]
        == [("locate", "complete")]
    ):
        return True
    return run.interrupted(row) or bool(trials and trials[-1].get("state") == "unavailable")


def targets(first, pin):
    root = first / "report.json"
    check(sha(root.read_bytes()) == pin, "different_summary")
    data = run.read(root)
    check(
        data.get("profile")
        in (
            "screen-v6",
            "execute-v7",
            "challenge-v8",
            "contract-v9",
            "judge-v10",
            "policy-v11",
            "critic-v12",
        )
        and data["index_policy"] == "bounded_tables_v2",
        "profile",
    )
    pairs = run.load_pairs(first / "manifest.json", report.PIN, first)
    check(all(r.get("profile") == data["profile"] for r in data["results"]), "inconsistent profile")
    todo = [p for p in pairs if disrupted(run.read(first / p[0]["id"] / "report.json"))]
    check(todo, "no_interrupted_tasks")
    return todo


def execute(
    todo,
    folder,
    key,
    *,
    executable=False,
    challenge=False,
    contract=False,
    judge=False,
    policy=False,
    critic=False,
):
    check(
        key
        and run.core.URL == run.core.bench.BASE_URL == "https://api.openai.com/v1"
        and MODEL == "gpt-6.2-sol",
        "not_official",
    )
    stop = threading.Event()

    def fresh(pair):
        if stop.is_set():
            return
        public, c = pair
        records, choices = [], []
        item = public["id"]
        with run.core.bench.live.database() as cluster:
            with observe(records), screening.observe(choices):
                row = run.core.one(
                    run.isolated_db(cluster),
                    folder / item,
                    public,
                    c,
                    key,
                    grounded=True,
                    adaptive=True,
                    screen=True,
                    executable=executable,
                    **({"challenge": True} if challenge else {}),
                    **({"critic": True} if critic else {}),
                    **({"policy": True} if policy else {}),
                    **({"judge": True} if judge else {}),
                    **({"contract": True} if contract else {}),
                )
        run.account(row, records)
        row.update(budget=records, screening=choices)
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
        atomic(folder / item / "report.json", row)
        print(item, row["stage"], row.get("diagnosis"), flush=True)
        if row.get("http") in (401, 403, 429) or row.get("failure") in (
            "accounting_mismatch",
            "model_mismatch",
        ):
            stop.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(fresh, todo))
    check(not stop.is_set(), "supplement_stopped")


def publish(first, folder, todo, pin, out):
    check(sha((first / "report.json").read_bytes()) == pin, "changed_parent")
    check(
        run.read(folder / "parent.json") == dict(report_sha256=pin, ids=[c["id"] for c, _ in todo]),
        "changed_scope",
    )
    seen = {r["task"] for r in run.read(first / "report.json")["results"] if r.get("task")}
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        archive = Path(work) / "proof.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for c, _ in todo:
                raw = run.read(folder / c["id"] / "report.json")
                row = report.base.audit_one(z, folder, "supplement", c, seen)
                check(
                    row["profile"] == run.read(first / "report.json")["profile"], "wrong_supplement"
                )
                row["budget"] = raw["budget"]
                if row["profile"] == "critic-v12":
                    row["critic"] = raw["critic"]
                    row["critic_budget"] = raw["critic_budget"]
                report.verify_trace(row["budget"], row)
                row["screening"] = report.verify_screen(raw["screening"], raw["budget"], row["ok"])
                if row["profile"] in ("policy-v11", "critic-v12"):
                    row["policy"] = raw["policy_trial"]
                if row["profile"] in ("judge-v10", "policy-v11", "critic-v12"):
                    row["judge"] = raw["judge"]
                if row["profile"] in ("contract-v9", "judge-v10", "policy-v11", "critic-v12"):
                    row["contract"] = raw["contract"]
                if row["profile"] in (
                    "challenge-v8",
                    "contract-v9",
                    "judge-v10",
                    "policy-v11",
                    "critic-v12",
                ):
                    row["challenge"] = raw["challenge"]
                if row["profile"] in (
                    "execute-v7",
                    "challenge-v8",
                    "contract-v9",
                    "judge-v10",
                    "policy-v11",
                    "critic-v12",
                ):
                    row["execution"] = report.verify_execution(
                        raw["execution"],
                        row["screening"],
                        row,
                        challenge=row.get("challenge"),
                        contract=row.get("contract"),
                        judge=row.get("judge"),
                        policy=row.get("policy"),
                        critic=row.get("critic"),
                        critic_budget=row.get("critic_budget"),
                    )
                rows.append(row)
            result = dict(
                label="supplement_only",
                model=MODEL,
                manifest_sha256=report.PIN,
                first_report_sha256=pin,
                **report.base.totals(rows),
                results=rows,
            )
            if rows and rows[0]["profile"] == "critic-v12":
                result["critic_summary"] = report.critic_summary(rows)
            report.add(z, "supplement.json", report.encode(result))
        atomic(Path(str(out) + ".json"), result)
        os.replace(archive, Path(str(out) + ".zip"))
    print(
        "Separate, not first run:",
        result["delivered"],
        "/",
        result["planned"],
        result["total_usage"],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("first", type=Path)
    p.add_argument("--report-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--key-file", type=Path)
    p.add_argument("--offline", action="store_true")
    args = p.parse_args()
    first = args.first.resolve()
    pin = args.report_sha256
    todo = targets(first, pin)
    folder = first.with_name("supplement-" + pin[:16])
    check(not any(Path(str(args.out) + s).exists() for s in (".json", ".zip")), "existing_output")
    if not args.offline:
        check(not folder.exists(), "already_started")
        key = (
            run.core.bench.file_key(args.key_file)
            if args.key_file
            else os.environ.pop("OPENAI_API_KEY", "")
        )
        check(key, "no_key")
        folder.mkdir()
        atomic(folder / "parent.json", dict(report_sha256=pin, ids=[c["id"] for c, _ in todo]))
        print(folder.name, len(todo), flush=True)
        profile = run.read(first / "report.json")["profile"]
        execute(
            todo,
            folder,
            key,
            executable=profile
            in (
                "execute-v7",
                "challenge-v8",
                "contract-v9",
                "judge-v10",
                "policy-v11",
                "critic-v12",
            ),
            **(
                {"challenge": True}
                if profile
                in ("challenge-v8", "contract-v9", "judge-v10", "policy-v11", "critic-v12")
                else {}
            ),
            **({"critic": True} if profile == "critic-v12" else {}),
            **({"policy": True} if profile in ("policy-v11", "critic-v12") else {}),
            **({"judge": True} if profile in ("judge-v10", "policy-v11", "critic-v12") else {}),
            **(
                {"contract": True}
                if profile in ("contract-v9", "judge-v10", "policy-v11", "critic-v12")
                else {}
            ),
        )
    publish(first, folder, todo, pin, args.out)


if __name__ == "__main__":
    main()
