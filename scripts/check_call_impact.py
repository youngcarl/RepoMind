"""Controlled edits to quote() on the bundled shop. Never import a target module."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from repomind import call_impact, proposal, sandbox, test_changes  # noqa: E402
from repomind.sample import SAMPLE_FILES  # noqa: E402
from repomind.snapshots import digest  # noqa: E402

PATH = "shop/pricing.py"
ORIGINAL = "def quote(order: Order) -> Quote:"
CASES = [
    ("required-positional", "def quote(order: Order, tenant: str) -> Quote:", "incompatible"),
    ("required-keyword", "def quote(order: Order, *, tenant: str) -> Quote:", "incompatible"),
    ("keyword-only", "def quote(*, order: Order) -> Quote:", "incompatible"),
    ("async-transition", "async def quote(order: Order) -> Quote:", "async_changed"),
    ("optional-positional", "def quote(order: Order, tenant: str = '') -> Quote:", "compatible"),
    ("optional-keyword", "def quote(order: Order, *, tenant=None) -> Quote:", "compatible"),
    ("accept-kwargs", "def quote(order: Order, **options) -> Quote:", "compatible"),
    ("accept-varargs", "def quote(order: Order, *extras) -> Quote:", "compatible"),
    ("annotation", "def quote(order) -> Quote:", None),
    ("format", "def quote( order: Order ) -> Quote:", None),
    ("positional-only", "def quote(order: Order, /) -> Quote:", "compatible"),
]


def controls(run_tests=False):
    rows = []
    for key, after, expected in CASES:
        updated, patch = sandbox.validate_edits(
            SAMPLE_FILES, [dict(path=PATH, before=ORIGINAL, after=after)]
        )
        change = proposal.Proposal(
            key,
            "fixture",
            digest(SAMPLE_FILES),
            sha256(patch.encode()).hexdigest(),
            SAMPLE_FILES,
            updated,
        )
        graph = proposal.analyze(change)
        tests = test_changes.analyze(change)
        checks = sandbox.verify(SAMPLE_FILES, updated, run_tests=run_tests)
        report = call_impact.analyze(change)
        items = report["items"]
        sites = [c for row in items for c in row["calls"]]
        expected_sites = (
            []
            if expected is None
            else [
                dict(path="shop/checkout.py", line=11, status=expected),
                dict(path="tests/test_checkout.py", line=19, status=expected),
            ]
        )
        ok = sites == expected_sites and len(items) == int(expected is not None)
        ok = ok and not report["unparsed"] and not report["omitted"]
        ok = ok and graph["added"]["edge_count"] == graph["removed"]["edge_count"] == 0
        ok = ok and not tests["items"] and not tests["unparsed"]
        ok = ok and all(c["status"] == "passed" for c in checks[:3])
        runtime = checks[3]["status"]
        expected_run = "failed" if expected in ("async_changed", "incompatible") else "passed"
        ok = ok and runtime == (expected_run if run_tests else "skipped")
        rows.append(
            dict(case=key, patch=change.patch_sha256, sites=sites, container=runtime, ok=ok)
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--builtin-docker",
        action="store_true",
        help="Run the bundled synthetic shop tests in the configured isolated container.",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    rows = controls(args.builtin_docker)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            labels = ", ".join(c["status"] for c in row["sites"])
            print(f"{row['case']:21} {row['container']:8} {labels or 'no shape change'}")
        print(
            f"{sum(r['ok'] for r in rows)}/{len(rows)} fixed call controls matched. No inference."
        )
    return int(not all(row["ok"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
