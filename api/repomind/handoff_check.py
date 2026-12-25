"""Offline, standard-library verification of portable review packages. No extraction or execution."""

from __future__ import annotations

import json
import re
import warnings
from collections import Counter
from datetime import datetime
from hashlib import sha256

from . import anchors, external_receipt, handoff, impact, indexer, materialize, sandbox, transplant
from .handoff_archive import read_archive
from .sample import SAMPLE_EDITS, SAMPLE_FILES
from .snapshots import digest

_ID = re.compile(r"[a-f0-9]{32}")
_HASH = re.compile(r"[a-f0-9]{64}")
_EXPECT = ("archive", "task", "base", "patch", "context", "result", "intake")
_FIELDS = {
    "version",
    "impact",
    "repository",
    "snapshot",
    "task_id",
    "mode",
    "model",
    "usage",
    "checks",
    "review",
    "created_by",
    "patch_sha256",
    "source_files",
}


class VerificationError(ValueError):
    """Only machine codes cross the trust boundary, never a filename or exception text."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(condition, code):
    if not condition:
        raise VerificationError(code)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _hash(value):
    return isinstance(value, str) and bool(_HASH.fullmatch(value))


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "manifest")
    return obj


def _reject_number(_):
    raise VerificationError("manifest")


def _manifest(raw, legacy):
    # The real document contains only strings, booleans, integers and null. Limit
    # object churn before parsing, even inside the archive's decompressed byte cap.
    _require(raw.count("[") + raw.count("{") + raw.count(",") < 300_000, "manifest")
    info = json.loads(
        raw, object_pairs_hook=_object, parse_float=_reject_number, parse_constant=_reject_number
    )
    _require(isinstance(info, dict) and type(info.get("version")) is int, "manifest")
    version = info["version"]
    _require(version in (1, 2), "version")
    _require(version == 2 or legacy, "legacy")
    required = _FIELDS | ({"integrity"} if version == 2 else set())
    if info.get("mode") == "external":
        _require(version == 2 and "context" not in info, "manifest")
        required.add("intake")
    _require(required <= info.keys() <= required | {"context", "discussions"}, "manifest")
    _require(_text(info["repository"]) and _text(info["created_by"]), "manifest")
    _require(isinstance(info["task_id"], str) and _ID.fullmatch(info["task_id"]), "manifest")
    _require(info["mode"] in ("remote", "demo", "external"), "manifest")
    # A JSON escape may introduce isolated surrogate code points despite valid ZIP UTF-8.
    json.dumps(info, ensure_ascii=False).encode("utf8")
    return info


def _scope(info, files, changed, patch):
    if info["mode"] == "external":
        _require(info["model"] is None, "context")
        return None
    if info["mode"] == "demo":
        _require(
            info["model"] is None
            and "context" not in info
            and files == SAMPLE_FILES
            and patch == sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)[1],
            "context",
        )
        return None
    scope = info.get("context")
    fields = {
        "digest",
        "revision",
        "model",
        "provider",
        "file_count",
        "excluded_paths",
        "inventory",
        "limits",
    }
    _require(
        isinstance(scope, dict) and fields <= scope.keys() <= fields | {"pinned_paths"}, "context"
    )
    _require(
        scope["revision"] == info["snapshot"]
        and _hash(scope["digest"])
        and scope["provider"] in ("openai", "anthropic")
        and _text(info["model"])
        and scope["model"] == info["model"]
        and type(scope["file_count"]) is int
        and scope["file_count"] == len(files)
        and scope["limits"]
        in (
            {"files": 6, "per_file": 11000, "characters": 26000},
            {"files": 6, "per_file": 11000, "characters": 26000, "single_pin": 26000},
        ),
        "context",
    )
    excluded, candidates = scope["excluded_paths"], scope["inventory"]
    pins = scope.get("pinned_paths", [])
    for paths in (excluded, candidates, pins):
        _require(
            isinstance(paths, list)
            and all(_text(p) and p in files for p in paths)
            and len(paths) == len(set(paths)),
            "context",
        )
    _require(
        excluded == sorted(excluded)
        and len(candidates) == min(len(files) - len(excluded), 100)
        and not set(candidates).intersection(excluded)
        and set(changed) <= set(candidates)
        and ("pinned_paths" not in scope or 1 <= len(pins) <= 2)
        and sorted(pins) == pins == candidates[: len(pins)]
        and all(files[p].strip() for p in pins)
        and (
            "single_pin" not in scope["limits"]
            or (scope["provider"] == "openai" and len(pins) == 1 and len(files[pins[0]]) > 11000)
        ),
        "context",
    )
    return scope["digest"]


def _review(info, patch):
    review = info["review"]
    required = {"decision", "comment", "actor", "at"}
    bindings = {"patch_sha256": info["patch_sha256"], "base_revision": info["snapshot"]}
    if info["mode"] == "external":
        bindings["intake_digest"] = digest(info["intake"])
    if info["version"] == 2:
        bindings["handoff_version"] = 2
        required.update(bindings)
    allowed = required | set(bindings) | {"thread_revision", "thread_digest"}
    _require(isinstance(review, dict) and required <= review.keys() <= allowed, "review")
    _require(
        review["decision"] == "approve"
        and _text(review["comment"])
        and _text(review["actor"])
        and review["actor"] != info["created_by"]
        and _text(review["at"])
        and datetime.fromisoformat(review["at"]).tzinfo is not None,
        "review",
    )
    _require(all(review[k] == v for k, v in bindings.items() if k in review), "review")
    if "discussions" not in info:
        _require(not {"thread_digest", "thread_revision"}.intersection(review), "discussions")
        return 0
    summary = info["discussions"]
    _require(
        isinstance(summary, dict) and summary.keys() == {"revision", "resolved"}, "discussions"
    )
    rows = summary["resolved"]
    _require(
        isinstance(rows, list)
        and 1 <= len(rows) <= 50
        and type(summary["revision"]) is int
        and type(review.get("thread_revision")) is int
        and 3 * len(rows) == summary["revision"] == review["thread_revision"]
        and _hash(review.get("thread_digest"))
        and "patch_sha256" in review,
        "discussions",
    )
    locations = anchors.changed_lines(patch)
    # Multiple threads on the same anchor are allowed after resolving a previous one.
    for item in rows:
        _require(
            isinstance(item, dict)
            and item.keys() == {"path", "side", "line"}
            and _text(item["path"])
            and item["side"] in ("old", "new")
            and type(item["line"]) is int
            and (item["path"], item["side"], item["line"]) in locations,
            "discussions",
        )
    return len(rows)


def _usage(info):
    usage = info["usage"]
    keys = {"input_tokens", "output_tokens", "calls"}
    _require(
        isinstance(usage, dict)
        and keys <= usage.keys() <= keys | {"reported_calls"}
        and all(type(n) is int and 0 <= n <= 3_000_000_000 for n in usage.values()),
        "usage",
    )
    if info["mode"] in ("demo", "external"):
        _require(not any(usage.values()), "usage")
    else:
        _require(2 <= usage["calls"] <= 3, "usage")
        if "reported_calls" in usage:
            reports = usage["reported_calls"]
            _require(
                reports <= usage["calls"]
                and max(usage["input_tokens"], usage["output_tokens"]) <= reports * 1_000_000_000,
                "usage",
            )


def _checks(info, files, updated):
    checks = info["checks"]
    _require(isinstance(checks, list) and len(checks) == 4, "checks")
    static = sandbox.verify(files, updated, run_tests=False)
    _require(
        len(static) == 4
        and checks[:3] == static[:3]
        and not any(row["status"] == "failed" for row in static),
        "checks",
    )
    if info["mode"] == "external":
        _require(static == checks, "checks")
    # This is the producer's claim, not an invitation to invoke Docker.
    last = checks[3]
    _require(
        isinstance(last, dict)
        and last.keys() == {"name", "status", "detail"}
        and last["name"] == static[3]["name"]
        and _text(last["detail"])
        and last["status"] in ("passed", "skipped"),
        "checks",
    )
    if last["status"] == "passed":
        _require(
            files == sandbox._BASELINE
            and re.fullmatch(
                r"unittest · [1-9][0-9]{0,5} 项通过 · [0-9]+(?:\.[0-9]+)? s", last["detail"]
            )
            and int(last["detail"].split()[2]) >= 8,
            "checks",
        )
    return sum(c["status"] == "skipped" for c in checks)


def _expect(expected, key, actual):
    if key in expected:
        _require(actual is not None and expected[key] == actual, "expect_" + key)


def _target_summary(files, patch, target, expected):
    # Keep model/fixture text, paths, line contents and compiler warnings out of CI logs.
    _require(isinstance(target, bytes), "target")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        snapshot = indexer.ingest(target)
        revision = digest(snapshot)
        _expect(expected, "target", revision)
        trial = transplant.preview(files, patch, snapshot)
    return dict(
        status=trial["status"],
        target_revision=revision,
        target_files=len(snapshot),
        result_revision=trial["result_revision"],
        files=dict(Counter(f["status"] for f in trial["files"])),
        hunks=dict(Counter(h["status"] for f in trial["files"] for h in f["hunks"])),
        failed_checks=sum(c["status"] == "failed" for c in trial["checks"]),
    )


def verify(
    data: bytes,
    *,
    expected: dict | None = None,
    allow_legacy: bool = False,
    target: bytes | None = None,
) -> dict:
    """Verify internal consistency and optional out-of-band values, not authorship."""
    expected = {} if expected is None else expected
    stage = "archive"
    try:
        allowed = set(_EXPECT)
        if target is not None:
            allowed.add("target")
        _require(isinstance(expected, dict) and set(expected) <= allowed, "expectation")
        _require(isinstance(data, bytes), stage)
        archive = sha256(data).hexdigest()
        _expect(expected, "archive", archive)
        entries = read_archive(data)
        stage = "manifest"
        info = _manifest(entries["verification.json"], allow_legacy)
        _expect(expected, "task", info["task_id"])
        files = {path[7:]: text for path, text in entries.items() if path.startswith("source/")}
        patch = entries["change.patch"]
        stage = "baseline"
        base = digest(files)
        _require(
            base == info["snapshot"]
            and info["source_files"]
            == {path: sha256(text.encode()).hexdigest() for path, text in files.items()},
            stage,
        )
        _expect(expected, "base", base)
        stage = "patch"
        sha = sha256(patch.encode()).hexdigest()
        _require(sha == info["patch_sha256"], stage)
        _expect(expected, "patch", sha)
        updated = materialize.apply_patch(files, patch)
        changed = sandbox.changed_paths(patch)
        result = digest(updated)
        _expect(expected, "result", result)
        stage = "review"
        if info["mode"] == "external":
            _require(external_receipt.valid(info["intake"], sha, result), "review")
        threads = _review(info, patch)
        _expect(expected, "intake", info["review"].get("intake_digest"))
        context = _scope(info, files, changed, patch)
        _expect(expected, "context", context)
        _usage(info)
        stage = "integrity"
        pr, readme = entries["PR.md"], entries["README.txt"]
        _require(pr.startswith("# RepoMind · 变更提案 " + info["task_id"][:8] + "\n"), stage)
        if info["version"] == 2:
            _require(
                readme == handoff.README
                and info["integrity"] == handoff.integrity(info, pr, readme, result),
                stage,
            )
        else:
            _require(readme == handoff.LEGACY_README, stage)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            stage = "checks"
            skipped = _checks(info, files, updated)
            stage = "impact"
            # Equality via canonical JSON avoids Python's True == 1 comparisons.
            computed = impact.for_patch(indexer.build_index(files), patch)
            _require(digest(info["impact"]) == digest(computed), stage)
        stage = "document"
        sections = handoff.audit_sections(
            computed,
            info["checks"],
            info["review"],
            info.get("intake", info.get("context")),
            info.get("discussions"),
        )
        base_line = handoff._block(info["repository"] + " @ " + base)
        _require(
            "\n\n## 基线与引用\n\n" + base_line + "\n" in pr
            and pr.endswith("\n\n" + "\n\n".join(sections) + "\n"),
            stage,
        )
        report = dict(
            ok=True,
            version=info["version"],
            task_id=info["task_id"],
            archive_sha256=archive,
            base_revision=base,
            patch_sha256=sha,
            result_revision=result,
            context_digest=context,
            changed_files=len(changed),
            source_files=len(files),
            resolved_threads=threads,
            candidate_tests=len(computed["tests"]),
            skipped_checks=skipped,
            expectations=sorted(expected),
            authenticated=False,
            executed_tests=False,
        )
        if info["mode"] == "external":
            report["intake"] = info["intake"]
            report["intake_digest"] = info["review"]["intake_digest"]
        if target is not None:
            stage = "target"
            _require(info["version"] == 2, "target_legacy")
            trial = _target_summary(files, patch, target, expected)
            report.update(handoff_verified=True, transplant=trial)
            if trial["status"] in ("conflict", "blocked"):
                report.update(ok=False, code="target_" + trial["status"])
        return report
    except VerificationError:
        raise
    except (ValueError, TypeError, LookupError, RecursionError, OverflowError, SyntaxError):
        raise VerificationError(stage) from None
