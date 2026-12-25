"""Fixed test-preservation controls. No imports of uploaded code or provider calls."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from repomind import sandbox, test_changes  # noqa: E402
from repomind.proposal import Proposal  # noqa: E402
from repomind.sample import SAMPLE_FILES  # noqa: E402
from repomind.snapshots import digest  # noqa: E402

PATH = "tests/test_refunds.py"
ASSERT = "self.assertEqual(amount, 23_000)"
NAME = "def test_only_refund_paid_amount(self):"
BLOCK = (
    "    "
    + NAME
    + '\n        amount = refund_amount(self.order, Receipt("R-01", 23_000))\n        '
    + ASSERT
)
CASES = [
    ("elide-check", ASSERT, "pass", "fewer_assertions"),
    ("constant-truth", ASSERT, "self.assertTrue(True)", "trivial_added"),
    ("same-operands", ASSERT, "self.assertEqual(amount, amount)", "trivial_added"),
    ("new-skip", NAME, '@unittest.skip("later")\n    ' + NAME, "skip_added"),
    ("skip-in-method", ASSERT, 'self.skipTest("later")', "skip_added"),
    ("dead-check", ASSERT, "return\n        " + ASSERT, "unreachable_added"),
    ("rename", NAME, "def test_new_name(self):", "removed"),
    ("delete", BLOCK, "", "removed"),
    ("change-text-only", ASSERT, "self.assertEqual( amount , 23000 )", None),
    ("add-assert", ASSERT, ASSERT + "\n        self.assertGreater(amount, 0)", None),
    ("assert-swap", ASSERT, "assert amount == 23_000", None),
]


def controls(run_tests=False):
    rows = []
    for name, before, after, expected in CASES:
        changed, patch = sandbox.validate_edits(
            SAMPLE_FILES, [dict(path=PATH, before=before, after=after)]
        )
        checks = sandbox.verify(SAMPLE_FILES, changed, run_tests=run_tests)
        sha = sha256(patch.encode()).hexdigest()
        proposal = Proposal(name, "sample", digest(SAMPLE_FILES), sha, SAMPLE_FILES, changed)
        result = test_changes.analyze(proposal)
        signals = sorted({reason for item in result["items"] for reason in item["signals"]})
        static = checks[2]["status"]
        container = checks[3]["status"]
        ok = expected in signals if expected else not signals
        ok = ok and not result["unparsed"] and not result["omitted"]
        ok = ok and static == ("failed" if expected == "removed" else "passed")
        expected_test = "skipped"
        if run_tests and expected != "removed":
            expected_test = "failed" if expected == "skip_added" else "passed"
        ok = ok and container == expected_test
        rows.append(
            dict(case=name, static=static, container=container, patch=sha, signals=signals, ok=ok)
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--builtin-docker",
        action="store_true",
        help="Also run the synthetic shop tests in the configured isolated container.",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    rows = controls(args.builtin_docker)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print("Case               Static   Docker   Advisory signals")
        for r in rows:
            print(
                f"{r['case']:18} {r['static']:8} {r['container']:8} {', '.join(r['signals']) or '-'}"
            )
        print(
            f"{sum(r['ok'] for r in rows)}/{len(rows)} fixed controls matched. No model inference."
        )
    return int(not all(r["ok"] for r in rows))


if __name__ == "__main__":
    sys.exit(main())
