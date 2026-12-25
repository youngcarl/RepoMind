"""Offline RepoMind change gate for CI. Requires the API Python environment."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from repomind import change_gate, change_gate_policy, indexer, materialize, sandbox  # noqa: E402


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            raise ValueError("duplicate")
        setattr(namespace, self.dest, values)


class GateParser(argparse.ArgumentParser):
    def error(self, message):
        # Do not reflect command arguments, paths or file content into build logs.
        raise ValueError("arguments")


def _args(argv):
    parser = GateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--self-test", action="store_true", help="Run built-in synthetic controls; use alone"
    )
    parser.add_argument("--base", type=Path, action=_Once, help="UTF-8 source ZIP snapshot")
    parser.add_argument("--patch", type=Path, action=_Once, help="RepoMind canonical change.patch")
    parser.add_argument(
        "--git-diff",
        type=Path,
        action=_Once,
        help="Raw Git diff (instead of --patch), normalized in memory",
    )
    parser.add_argument("--policy", type=Path, action=_Once, help="Trusted gate-policy/v1 JSON")
    parser.add_argument(
        "--handoff",
        type=Path,
        action=_Once,
        help="Reviewed RepoMind v2 handoff ZIP, instead of --base and --patch",
    )
    parser.add_argument(
        "--format",
        choices=("json", "sarif", "gitlab"),
        action=_Once,
        help="Output format; JSON by default",
    )
    for key in ("archive", "base", "patch", "result", "policy", "raw", "intake"):
        parser.add_argument(
            "--expect-" + key, action=_Once, help="Compare trusted " + key + " digest"
        )
    args = parser.parse_args(argv)
    if args.self_test:
        if any(value is not None for key, value in vars(args).items() if key != "self_test"):
            raise ValueError
        return args
    if args.handoff is not None:
        if any(x is not None for x in (args.base, args.patch, args.git_diff, args.expect_raw)):
            raise ValueError
    elif (
        args.base is None
        or (args.patch is None) == (args.git_diff is None)
        or args.expect_intake is not None
        or (args.git_diff is None and args.expect_raw is not None)
    ):
        raise ValueError
    return args


def _read(path, limit):
    if not path.is_file():
        raise ValueError
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError
    return data


def evaluate(args):
    policy = None
    if args.policy is not None:
        policy = change_gate_policy.read(_read(args.policy, change_gate_policy.MAX_POLICY_BYTES))
    anchors = {}
    if args.handoff is not None:
        from repomind import handoff_archive, handoff_check

        # Re-use the same bounded bytes; do not reopen an input that could have been replaced.
        archive = _read(args.handoff, handoff_archive.MAX_ARCHIVE_BYTES)
        result = handoff_check.verify(archive)
        if "intake_digest" in result:
            anchors["intake_digest"] = result["intake_digest"]
        entries = handoff_archive.read_archive(archive)
        files = {key[7:]: value for key, value in entries.items() if key.startswith("source/")}
        patch = entries["change.patch"]
    else:
        archive = _read(args.base, indexer.MAX_ARCHIVE_BYTES)
        files = indexer.ingest(archive)
        if args.git_diff is not None:
            from repomind.external_diff import normalize

            raw = _read(args.git_diff, sandbox.MAX_PATCH_BYTES)
            patch = normalize(files, raw.decode("utf-8")).patch
            anchors["raw_sha256"] = sha256(raw).hexdigest()
        else:
            patch = _read(args.patch, sandbox.MAX_PATCH_BYTES).decode("utf-8")
    updated = materialize.apply_patch(files, patch)
    report = change_gate.assess(files, updated, policy=policy)
    report.update(
        **anchors,
        input="handoff" if args.handoff is not None else ("git-diff" if args.git_diff else "patch"),
        source_files=len(files),
        archive_sha256=sha256(archive).hexdigest(),
        authenticated=False,
        expectations=[],
    )
    for key, field in (
        ("archive", "archive_sha256"),
        ("base", "base_revision"),
        ("patch", "patch_sha256"),
        ("result", "result_revision"),
        ("policy", "policy_digest"),
        ("raw", "raw_sha256"),
        ("intake", "intake_digest"),
    ):
        expected = getattr(args, "expect_" + key)
        if expected is not None:
            if expected != report.get(field):
                raise ValueError
            report["expectations"].append(key)
    return report


def _controls():
    """Check the installed policy with fixed positive/negative controls, not a benchmark."""
    from repomind.change_gate_sarif import render

    checks = [
        ("compatible", "def f(x): pass", "def f(x, y=0): pass", "pass", []),
        ("narrowed", "def f(x): pass", "def f(x, y): pass", "review", ["API_REQUIRED"]),
        (
            "weakened",
            "def test_x(): assert x",
            "def test_x(): assert True",
            "block",
            ["TEST_TRIVIAL_ADDED"],
        ),
        ("invalid_baseline_risk", "x =", "exec(payload)", "block", ["PY_RISK", "PY_BASELINE"]),
    ]
    results = []
    for name, source, target, verdict, codes in checks:
        files = {"control.py": source}
        _, patch = sandbox._patch(files, {"control.py": target})
        report = change_gate.assess(files, materialize.apply_patch(files, patch))
        ids = [x["ruleId"] for x in render(report)["runs"][0]["results"]]
        results.append(
            dict(
                name=name,
                verdict=report["verdict"],
                codes=ids,
                ok=report["verdict"] == verdict and ids == codes,
            )
        )
    return dict(
        schema="repomind.gate-controls/v1", ok=all(r["ok"] for r in results), controls=results
    )


def main(argv=None):
    try:
        args = _args(argv)
        if args.self_test:
            report = _controls()
            status = 0 if report["ok"] else 2
        else:
            report = evaluate(args)
            status = 0 if report["verdict"] == "pass" else 1
        if args.format == "sarif":
            from repomind.change_gate_sarif import render

            report = render(report)
        elif args.format == "gitlab":
            from repomind.change_gate_gitlab import render

            report = render(report)
    except (ValueError, OSError, RecursionError, OverflowError):
        report = {"schema": "repomind.gate-error/v1", "code": "invalid_input"}
        status = 2
    print(json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
