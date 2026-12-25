"""Adversarial semantic checks independent of ZIP framing and live API tests."""

import io
import json
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from repomind import anchors, handoff, indexer, sandbox
from repomind.handoff_archive import read_archive
from repomind.handoff_check import VerificationError, verify
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES
from repomind.snapshots import digest

CLI = Path(__file__).resolve().parents[2] / "scripts" / "verify_handoff.py"
CANARY = "PRIVATE_APPROVER_COMMENT_123"
ZERO = "0" * 64


def fixture(*, legacy=False, remote=False, thread=False, external=False):
    files = SAMPLE_FILES.copy()
    after, patch = sandbox.validate_edits(files, SAMPLE_EDITS)
    repo = SimpleNamespace(
        name="合成仓库", files=files, revision=digest(files), graph=indexer.build_index(files)
    )
    review = dict(
        actor="Reviewer",
        comment=CANARY,
        at="2026-01-01T00:00:00+00:00",
        decision="approve",
    )
    if not legacy:
        review.update(
            base_revision=repo.revision,
            patch_sha256=sha256(patch.encode()).hexdigest(),
            handoff_version=2,
        )
    task = SimpleNamespace(
        id="ab" * 16,
        mode="remote" if remote else "demo",
        requested_by="Developer",
        diff=patch,
        summary="需求合成样例",
        prompt="调整满减",
        refs=[],
        plan=["覆盖边界"],
        status="approved",
        review=review,
        model="synthetic" if remote else None,
        usage=dict(calls=2 if remote else 0, input_tokens=0, output_tokens=0, reported_calls=0),
        checks=sandbox.verify(files, after, run_tests=False),
    )
    receipt = discussions = None
    if remote:
        receipt = dict(
            digest="3" * 64,
            provider="openai",
            model=task.model,
            revision=repo.revision,
            excluded_paths=["README.md"],
            file_count=len(files),
            inventory=sorted(set(files) - {"README.md"}),
            limits={"files": 6, "per_file": 11000, "characters": 26000},
        )
    if external:
        task.mode = "external"
        receipt = dict(
            schema="repomind.intake/v1",
            producer="codex",
            raw_sha256="a" * 64,
            patch_sha256=review["patch_sha256"],
            candidate_revision=digest(after),
            gate_schema="repomind.gate/v1",
            gate_sha256="b" * 64,
            verdict="review",
            findings=1,
        )
        review["intake_digest"] = digest(receipt)
    if thread:
        p, s, n = min(anchors.changed_lines(patch))
        task.review.update(thread_digest="c" * 64, thread_revision=6)
        # A resolved anchor may be reused by another thread.
        discussions = dict(revision=6, resolved=[dict(path=p, side=s, line=n)] * 2)
    return handoff.package(task, repo, receipt=receipt, discussions=discussions)


def rebuild(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as z:
        for path, text in files.items():
            z.writestr(path, text.encode())
    return stream.getvalue()


def modify(data, transforms, *, rehash=False):
    files = read_archive(data)
    info = json.loads(files["verification.json"])
    for path, value in transforms:
        tree = info
        for key in path[:-1]:
            tree = tree[key]
        tree[path[-1]] = value
    if rehash:
        info["integrity"] = handoff.integrity(
            info, files["PR.md"], files["README.txt"], info["integrity"]["result_revision"]
        )
    files["verification.json"] = json.dumps(info)
    return rebuild(files)


def reject(data, code, **options):
    with pytest.raises(VerificationError) as error:
        verify(data, **options)
    assert str(error.value) == error.value.code == code


def test_old_approval_is_explicit_and_never_upgraded():
    legacy = fixture(legacy=True)
    reject(legacy, "legacy")
    result = verify(legacy, allow_legacy=True)
    assert result["version"] == 1 and result["skipped_checks"] == 1
    assert not result["authenticated"] and not result["executed_tests"]
    assert result["expectations"] == [] and CANARY not in str(result)
    reject(modify(fixture(), [(("version",), 1)]), "manifest", allow_legacy=True)


@pytest.mark.parametrize(
    "name,code",
    [
        ("PR.md", "integrity"),
        ("README.txt", "integrity"),
        ("source/README.md", "baseline"),
        ("change.patch", "patch"),
        ("verification.json", "manifest"),
    ],
)
def test_member_mutation_after_repacking(name, code):
    entries = read_archive(fixture())
    entries[name] += "tamper"
    reject(rebuild(entries), code)


@pytest.mark.parametrize(
    "bad",
    [
        '{"version":2,"version":1}',
        '{"version":2.0}',
        '{"x": NaN}',
        '{"n":Infinity}',
        "{" + "[" * 2500 + "0" + "]" * 2500 + "}",
        "42",
        "[]",
        "null",
        '{"version":true}',
        '{"version":' + "9" * 5000 + "}",
    ],
)
def test_invalid_json_is_not_reported_as_a_valid_bundle(bad):
    entries = read_archive(fixture())
    entries["verification.json"] = bad
    reject(rebuild(entries), "manifest")


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("rating", "n/a", "manifest"),
        ("review.actor", "Developer", "review"),
        ("review.actor", None, "review"),
        ("review.decision", "reject", "review"),
        ("review.patch_sha256", ZERO, "review"),
        ("review.base_revision", ZERO, "review"),
        ("review.handoff_version", 1, "review"),
        ("review.at", "not-a-date", "review"),
        ("review.thread_revision", 3, "discussions"),
        ("review.thread_digest", None, "discussions"),
        ("discussions.revision", True, "discussions"),
        ("discussions.resolved", [], "discussions"),
        ("discussions.resolved.0.line", True, "discussions"),
        ("discussions.resolved.0.side", "other", "discussions"),
        ("discussions.resolved.0.path", "README.md", "discussions"),
        ("discussions.resolved.1.line", 12345, "discussions"),
        ("context.limits.per_file", 11001, "context"),
        ("context.inventory", ["README.md"], "context"),
        ("context.pinned_paths", ["README.md"], "context"),
        ("context.pinned_windows", ["extra"], "context"),
        ("context.provider", "different", "context"),
        ("context.revision", ZERO, "context"),
        ("context.digest", "x" * 64, "context"),
        ("context.file_count", True, "context"),
        ("usage.input_tokens", 12345, "usage"),
        ("usage.reported_calls", True, "usage"),
        ("usage.calls", 4, "usage"),
        ("checks.0.status", "failed", "checks"),
        ("checks.1.detail", "unverified", "checks"),
        ("checks.3.status", "passed", "checks"),
        ("impact.tests", [], "impact"),
        ("impact.affected.0.distance", True, "impact"),
        ("impact.dependencies", None, "impact"),
        ("review.comment", "unexpected", "document"),
        ("repository", "other", "document"),
    ],
)
def test_semantic_mismatches_even_after_rehash(key, value, code):
    source = fixture(remote=True, thread=True)
    path = tuple(int(k) if k.isdigit() else k for k in key.split("."))
    reject(modify(source, [(path, value)], rehash=True), code)


def test_changed_file_cannot_be_excluded_even_with_another_valid_subset():
    source = fixture(remote=True)
    excluded = ["shop/pricing.py"]
    reject(
        modify(
            source,
            [
                (("context", "inventory"), sorted(set(SAMPLE_FILES) - set(excluded))),
                (("context", "excluded_paths"), excluded),
            ],
            rehash=True,
        ),
        "context",
    )


def test_opaque_values_need_an_independent_anchor():
    source = fixture(remote=True, thread=True)
    result = verify(source)
    assert result["resolved_threads"] == 2
    # A new, internally coherent measurement is NOT proof of authentic usage.
    updated = modify(source, [(("usage", "reported_calls"), 1)], rehash=True)
    assert not verify(updated)["authenticated"]
    reject(updated, "expect_archive", expected={"archive": result["archive_sha256"]})
    repacked = rebuild(read_archive(source))
    assert verify(repacked)["result_revision"] == result["result_revision"]
    reject(repacked, "expect_archive", expected={"archive": result["archive_sha256"]})


def test_result_and_all_documents_bound_but_not_trusted():
    source = fixture()
    for key in ("result_revision", "pr_sha256", "readme_sha256", "manifest_sha256"):
        reject(modify(source, [(("integrity", key), ZERO)]), "integrity")
    reject(modify(source, [(("review", "comment"), "rewritten")]), "integrity")
    reject(modify(source, [(("version",), 42)]), "version")
    reject(source, "expectation", expected={"unknown": "value"})
    reject(source, "expect_context", expected={"context": ZERO})


def test_duplicate_and_surrogate_inside_manifest_fail_without_output():
    source = read_archive(fixture())
    for extra in ('"actor":"extra",', r'"field":"\ud800",'):
        entries = dict(source)
        entries["verification.json"] = source["verification.json"].replace(
            '"actor":', extra + '"actor":', 1
        )
        reject(rebuild(entries), "manifest")


@pytest.mark.parametrize("status", ["ready", "already_applied", "conflict", "blocked"])
def test_transplant_ci_gate_preserves_original_binding_and_redacts_content(tmp_path, status):
    package = tmp_path / "handoff.zip"
    target = tmp_path / "target.zip"
    package.write_bytes(fixture(remote=True, thread=True))
    approved, _ = sandbox.validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    files = dict(SAMPLE_FILES)
    key = "shop/pricing.py"
    if status == "ready":
        files[key] = "# target-only change\n" + files[key]
    elif status == "already_applied":
        files.update(approved)
    elif status == "conflict":
        del files[key]
    else:
        files[key] = "INTERNAL_TARGET = )\n" + files[key]
    files["INTERNAL_TARGET.md"] = "target-only change"
    target.write_bytes(rebuild(files))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    r = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-X",
            "utf8",
            str(CLI),
            str(package),
            "--target",
            str(target),
            "--expect-target",
            digest(files),
            "--expect-result",
            digest(approved),
            "--json",
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=15,
        check=False,
    )
    proceed = status in ("ready", "already_applied")
    assert r.returncode == (0 if proceed else 3)
    assert r.stderr == b""
    assert all(
        secret.encode() not in r.stdout
        for secret in [
            CANARY,
            "target-only",
            "INTERNAL_TARGET",
            "pricing.py",
            "CheckoutTests",
            "class ",
        ]
    )
    result = json.loads(r.stdout)
    assert result["handoff_verified"] and result["ok"] == proceed
    assert result["result_revision"] == digest(approved)
    assert result["expectations"] == ["result", "target"]
    assert not result["authenticated"] and not result["executed_tests"]
    trial = result["transplant"]
    assert trial["status"] == status and trial["target_revision"] == digest(files)
    assert sum(trial["hunks"].values()) == 3 and sum(trial["files"].values()) == 2
    assert set(trial) == {
        "status",
        "target_revision",
        "target_files",
        "files",
        "hunks",
        "result_revision",
        "failed_checks",
    }
    if status == "ready":
        assert trial["result_revision"] == digest(sandbox.validate_edits(files, SAMPLE_EDITS)[0])
        assert trial["hunks"] == {"relocated": 2, "exact": 1}
    else:
        assert trial["result_revision"] is None
    if not proceed:
        assert result["code"] == "target_" + status
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    "bad",
    [b"", b"bad zip", None, b"PK" * 4194305],
    ids=["empty", "malformed", "missing", "oversize"],
)
def test_transplant_invalid_target_and_no_legacy_downgrade(bad):
    if bad is not None:
        reject(fixture(), "target", target=bad)
    else:
        reject(fixture(), "expectation", expected={"target": ZERO})
    target = rebuild(SAMPLE_FILES)
    reject(fixture(), "expect_target", target=target, expected={"target": ZERO})
    reject(fixture(legacy=True), "target_legacy", target=target, allow_legacy=True)


def test_transplant_cli_missing_target_and_option_combinations(tmp_path):
    pkg = tmp_path / "approved.zip"
    pkg.write_bytes(fixture())
    for args, code in [
        (["--target", "absent.zip"], 1),
        (["--expect-target", ZERO], 2),
        (["--target", "t.zip", "--allow-legacy"], 2),
        (["--target", "t.zip", "--expect-target", ZERO, "--expect-target", ZERO], 2),
    ]:
        run = subprocess.run(
            [sys.executable, "-I", "-S", str(CLI), str(pkg), "--json", *args],
            cwd=tmp_path,
            capture_output=True,
            timeout=15,
            check=False,
        )
        assert run.returncode == code
        if code == 1:
            assert json.loads(run.stdout) == {"ok": False, "code": "target"}


def test_cli_input_error_and_invalid_options_are_distinct(tmp_path):
    path = tmp_path / (CANARY + ".zip")
    cmd = [sys.executable, "-I", "-S", str(CLI), str(path), "--json"]

    def run(*extra):
        result = subprocess.run(cmd + list(extra), capture_output=True, timeout=15)
        assert CANARY.encode() not in result.stdout + result.stderr
        return result

    missing = run()
    assert missing.returncode == 1 and json.loads(missing.stdout) == {"ok": False, "code": "input"}
    path.write_bytes(fixture())
    duplicate = run("--expect-base", ZERO, "--expect-base", ZERO)
    assert duplicate.returncode == 2 and not duplicate.stdout
    invalid = run("--expect-patch", "AB" * 32)
    assert invalid.returncode == 2 and not invalid.stdout
    path.write_bytes(b"not-a-zip " + CANARY.encode())
    malformed = run()
    assert malformed.returncode == 1 and not malformed.stderr
    assert json.loads(malformed.stdout) == {"ok": False, "code": "archive"}


def test_external_handoff_stays_offline(tmp_path):
    data = fixture(external=True, thread=True)
    report = verify(data)
    assert report["intake"]["producer"] == "codex"
    assert report["resolved_threads"] == 2 and report["context_digest"] is None
    assert not report["authenticated"] and not report["executed_tests"]
    target = tmp_path / "external.zip"
    target.write_bytes(data)
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(CLI), str(target), "--json"],
        capture_output=True,
        check=True,
    )
    assert json.loads(proc.stdout)["intake"] == report["intake"]


@pytest.mark.parametrize(
    "path,value",
    [
        (("model",), "new"),
        (("usage", "calls"), 2),
        (("intake", "producer"), "cursor"),
        (("intake", "verdict"), "block"),
        (("intake", "candidate_revision"), ZERO),
        (("review", "intake_digest"), ZERO),
        (("checks", 3, "status"), "passed"),
        (("version",), 1),
        (("mode",), "demo"),
        (("context",), {}),
    ],
)
def test_reject_foreign_origin_mutations(path, value):
    data = modify(fixture(external=True), [(path, value)], rehash=True)
    with pytest.raises(VerificationError):
        verify(data, allow_legacy=True)


def test_intake_anchor_is_required_when_supplied(tmp_path):
    data = fixture(external=True)
    anchor = verify(data)["intake_digest"]
    assert anchor == digest(verify(data)["intake"])
    for content, expect in [(data, ZERO), (fixture(), anchor), (fixture(remote=True), anchor)]:
        with pytest.raises(VerificationError, match="expect_intake"):
            verify(content, expected={"intake": expect})
    path = tmp_path / "external.zip"
    path.write_bytes(data)
    argv = [sys.executable, "-I", "-S", str(CLI), str(path), "--json", "--expect-intake"]
    good = subprocess.run([*argv, anchor], capture_output=True, check=True)
    assert json.loads(good.stdout)["expectations"] == ["intake"]
    bad = subprocess.run([*argv, ZERO], capture_output=True)
    assert bad.returncode == 1 and json.loads(bad.stdout)["code"] == "expect_intake"
