"""Run at most two *separate* official OpenAI trials on previously unsolved cases.

No answer, prior diff, diagnostic text, hidden input or grading output enters the prompt.
Use -I, a real terminal and --prompt for an ephemeral key, or OPENAI_API_KEY1.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss_bench as bench  # noqa: E402

IDS = [c["id"] for c in bench.box.CASES]


def unresolved(batch, scheduled, *, initial=False, strategy=None):
    """Reject incomplete batches and availability failures instead of retrying them."""
    rows = batch["results"]
    check = bench.check
    check(
        batch.get("mode") == "openai"
        and batch.get("model_evaluation") is True
        and batch.get("retry") is True
        and scheduled
        and batch["planned"] == batch["attempted"] == len(scheduled)
        and scheduled == [r["id"] for r in rows]
        and (not initial or scheduled == IDS),
        "incomplete_or_unpaired",
    )
    if initial:
        check(
            strategy is None and all("strategy" not in r and "profile" not in r for r in rows),
            "unexpected_strategy",
        )
    else:
        if strategy is None:
            strategy = rows[0].get("strategy")
        check(
            isinstance(strategy, str)
            and strategy in bench.FOLLOWUP_HINTS
            and all(r.get("strategy") == strategy for r in rows),
            "wrong_strategy",
        )
    cases = {c["id"]: c for c in bench.box.CASES}
    tasks = set()
    for r in rows:
        task = r.get("task")
        check(
            isinstance(task, str) and task.strip() and task == task.strip() and task not in tasks,
            "invalid_task",
        )
        tasks.add(task)
        case = cases[r["id"]]
        check(
            all(r[k] == case[k] for k in ("issue", "revision", "project"))
            and r["model"] == (bench.MODEL if initial else bench.FOLLOWUP_MODEL),
            "different_fixture_or_model",
        )
    rates = bench.score(rows, IDS, remote=True, retry=True)
    check(
        all(
            rates[k] is not None and rates[k] == batch[k]
            for k in ("behavior_rate", "delivery_rate")
        ),
        "incomplete_evidence",
    )
    return [r["id"] for r in rows if not r.get("behavior_passed")]


def credential(prompt):
    key = os.environ.pop("OPENAI_API_KEY1", "").strip()
    os.environ.pop("OPENAI_API_KEY", None)
    if not key and prompt:
        if not sys.stdin.isatty():
            raise SystemExit("Use a private interactive terminal.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("OpenAI API key (hidden, memory only): ").strip()
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit("Valid OPENAI_API_KEY1 or --prompt required. No request made.")
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repeat", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--prompt", action="store_true")
    source.add_argument("--key-file", type=Path, help="File containing exactly one OpenAI API key.")
    parser.add_argument("--passes", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    original = json.loads((args.repeat / "report.json").read_text("utf8"))
    todo = unresolved(original, IDS, initial=True)
    seen = {r["task"] for r in original["results"]}
    if not todo:
        return 0
    bench.check(bench.BASE_URL == "https://api.openai.com/v1", "wrong_endpoint")
    print("RepoMind | api.openai.com |", bench.FOLLOWUP_MODEL, "| cases:", ", ".join(todo))
    print("Only failed cases. Max API calls:", 3 * len(todo) * args.passes, flush=True)
    key = bench.file_key(args.key_file) if args.key_file else credential(args.prompt)
    for strategy in ("contract", "invariants")[: args.passes]:
        batch = bench.run("openai", key, only=todo, retry=True, strategy=strategy)
        todo = unresolved(batch, todo, strategy=strategy)
        tasks = {r["task"] for r in batch["results"]}
        bench.check(seen.isdisjoint(tasks), "reused_task")
        seen.update(tasks)
        if not todo:
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
