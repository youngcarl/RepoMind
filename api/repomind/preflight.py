"""Offline readiness check for split team deployments. No DB, model or network I/O."""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind.config import Config


def _independent_review(cfg: Config) -> bool:
    # Key rotation can produce multiple principals for one actor.
    developers: dict[str, set[str]] = defaultdict(set)
    reviewers: dict[str, set[str]] = defaultdict(set)
    for person in cfg.keys.values():
        group = developers if person.role == "developer" else reviewers
        group[person.workspace].add(person.actor)
    if not developers or developers.keys() != reviewers.keys():
        return False
    return all(
        len(reviewers[space]) > 1 or reviewers[space].isdisjoint(actors)
        for space, actors in developers.items()
    )


def check(component: str) -> str | None:
    """Return only fixed diagnostics. Never print configuration or raw exceptions."""
    if component not in ("api", "worker"):
        return "Usage: python -m repomind.preflight api|worker"
    env = os.environ
    if env.get("REPOMIND_DEMO") != "0" or env.get("REPOMIND_EMBEDDED") != "0":
        return "Require REPOMIND_DEMO=0 and REPOMIND_EMBEDDED=0 for split team mode."
    worker = component == "worker"
    if env.get("REPOMIND_KEYS" if worker else "REPOMIND_API_KEY"):
        return "Keep API login tokens and worker model credentials in separate environments."
    try:
        cfg = Config.load(worker=worker)
        if not cfg.remote:
            return "Configure a remote provider for team preflight."
    except (RuntimeError, ValueError, OverflowError, KeyError):
        return "Invalid team configuration. Check identity map, provider settings and quota."
    if not worker and not _independent_review(cfg):
        return "Every workspace needs a developer and an independent reviewer per developer."
    return None


def main(args: list[str]) -> int:
    issue = check(args[0] if len(args) == 1 else "")
    if issue:
        print(issue, file=sys.stderr)
        return 2
    print(f"TEAM_PREFLIGHT_OK {args[0]}: local checks only; no external services contacted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
