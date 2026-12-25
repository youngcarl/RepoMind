"""Regression checks for immutable patching, git compatibility and test isolation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from repomind import sandbox
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PROMPT
from repomind.sandbox import validate_edits, verify


def edit(before: str, after: str, path: str = "main.py") -> dict:
    return {"path": path, "before": before, "after": after}


def statuses(checks: list[dict]) -> list[str]:
    return [check["status"] for check in checks]


def test_fixture_is_reviewable_and_reorderable():
    source = SAMPLE_FILES.copy()
    changed, patch = validate_edits(source, SAMPLE_EDITS)
    assert source == SAMPLE_FILES
    assert len(source) >= 8
    assert "200 元" in SAMPLE_PROMPT
    assert patch.startswith("--- a/shop/pricing.py\n+++ b/shop/pricing.py\n")
    assert "+++ b/tests/test_checkout.py\n" in patch
    assert "+    def test_exact_threshold" in patch
    assert "+THRESHOLD_CENTS = 20_000" in patch
    assert (changed, patch) == validate_edits(source, SAMPLE_EDITS[::-1])
    assert statuses(verify(source, changed)) == ["passed", "passed", "passed", "skipped"]


def test_anchors_are_never_resolved_against_insertions():
    source = {"main.py": "first-second", "other.md": "immutable"}
    changed, _ = validate_edits(source, [edit("first", "second"), edit("second", "last")])
    assert changed == {"main.py": "second-last", "other.md": "immutable"}
    assert source["main.py"] == "first-second"
    with pytest.raises(ValueError, match="锚点缺失"):
        validate_edits(source, [edit("first", "added"), edit("added", "last")])


@pytest.mark.parametrize(
    "edits",
    [
        [],
        None,
        {"path": "main.py"},
        ["not an edit"],
        [{"path": "main.py", "before": "abc"}],
        [dict(edit("abc", "def"), mode="delete")],
        [edit("abc", "def")] * 7,
        [edit("", "def")],
        [edit("abc", "abc")],
        [edit("aa", "overlapping matches")],
        [edit("abc", "1"), edit("bc", "2")],
        [edit("abc", "1"), edit("abc", "2")],
        [edit("abc", "2", "nonexistent.py")],
        [edit("abc", "2", ["not a string"])],
        [edit("abc", None)],
        [edit("abc", "测" * 2800)],
        [edit("abc", "nul\x00byte")],
        [edit("abc", "text\u202eright")],
        [edit("abc", "new\r\nline")],
        [edit("abc", "not valid utf8:\ud800")],
        [edit("abc", 'password="example-for-redaction"')],
    ],
)
def test_malformed_or_unsafe_edits_have_no_partial_effect(edits):
    files = {"main.py": "abc\nxaaa\n"}
    with pytest.raises(ValueError):
        validate_edits(files, edits)
    assert files == {"main.py": "abc\nxaaa\n"}


@pytest.mark.parametrize(
    "path",
    [
        "/root.py",
        "../parent.py",
        "a/../bad.py",
        "a\\b.py",
        "CON.py",
        "C:/abs.py",
        ".git/config",
        ".env",
        "nested/.hidden.py",
        "foo\tbad.py",
        "bad\npath.py",
    ],
)
def test_even_a_matching_unsafe_path_is_not_patchable(path):
    with pytest.raises(ValueError):
        validate_edits({path: "x"}, [edit("x", "y", path)])


def test_file_count_size_and_patch_budget():
    files = {f"m{n}.py": f"x={n}" for n in range(5)}
    with pytest.raises(ValueError, match="4 个文件"):
        validate_edits(files, [edit("x", "y", name) for name in files])
    with pytest.raises(ValueError, match="128 KiB"):
        validate_edits({"main.py": "x" + " " * 131071}, [edit("x", "yy")])
    with pytest.raises(ValueError, match="64 KiB"):
        validate_edits({"main.py": "x" + " " * 33000}, [edit("x", "yy")])
    with pytest.raises(ValueError, match="8,000"):
        validate_edits({"main.py": "x" + "\n" * 8001}, [edit("x", "yy")])


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        ("demo.txt", "old value", "new value"),
        ("empty.py", "x = 1\n", ""),
        ("src/中文 路径.py", "v = 0\n", "v = 1"),
        ("src/tests/test case.py", "x = 1", "x = 2\n"),
        ("src/multi.py", "line1\nline2\nline3", "line1\nline3"),
        ("src/delete.py", "a = 1\nb = 2\n", "a = 1\n"),
    ],
)
def test_git_round_trip_with_source_edge_cases(tmp_path, path, before, after):
    files = {path: before}
    changed, patch = validate_edits(files, [edit(before, after, path)])
    assert changed[path] == after
    _git_apply(tmp_path, files, changed, patch)


def test_git_round_trip_sample(tmp_path):
    changed, patch = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    _git_apply(tmp_path, SAMPLE_FILES, changed, patch)


def _git_apply(root: Path, before: dict, changed: dict, patch: str):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    for name, source in before.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(source.encode("utf-8"))
    for flags in (["--check"], []):
        subprocess.run(
            [git, "-c", "core.autocrlf=false", "apply", *flags, "-"],
            input=patch.encode("utf-8"),
            cwd=root,
            capture_output=True,
            check=True,
        )
    assert {path: (root / path).read_bytes().decode("utf-8") for path in before} == changed


def test_verification_fails_closed_and_never_calls_docker(monkeypatch):
    def fail(*_args):
        pytest.fail("container requested for an invalid or non-sample change")

    monkeypatch.setattr(sandbox, "_docker_test", fail)
    files = {"script.py": "n=1"}
    for changed in ({}, files.copy(), {"script.py": "ok", "new.py": "n=12"}):
        assert statuses(verify(files, changed, run_tests=True)) == ["failed"] + ["skipped"] * 3
    assert statuses(verify(files, {"script.py": "n=2"}, run_tests=True)) == ["passed"] * 3 + [
        "skipped"
    ]
    for body in ("n=1 +", "return 0"):
        checks = verify(files, {"script.py": body}, run_tests=True)
        assert statuses(checks) == ["passed", "failed", "skipped", "skipped"]
        assert "script.py:1" in checks[1]["detail"]
    for body in ("import socket", "from os import getenv", "eval('3')"):
        checks = verify(files, {"script.py": body}, run_tests=True)
        assert statuses(checks) == ["passed", "passed", "failed", "skipped"]
    edited = {**SAMPLE_FILES, "tests/test_checkout.py": "pass\n"}
    assert "测试被删除" in verify(SAMPLE_FILES, edited, run_tests=True)[2]["detail"]
    assert statuses(verify({"a.ts": "ok"}, {"a.ts": "no"})) == ["passed"] + ["skipped"] * 3


def test_existing_risk_does_not_mask_new_calls_or_duplicate_test_deletion():
    original = "def test_example(): pass\ndef test_example(): pass\neval('1')\n"
    for modified in [original + "eval('2')\n", original.split("\n", 1)[1]]:
        checks = verify({"main.PY": original}, {"main.PY": modified})
        assert checks[2]["status"] == "failed"


def test_complexity_budget_precedes_ast(monkeypatch):
    def should_not_parse(*_args):
        pytest.fail("pathological expression reached AST parser")

    monkeypatch.setattr(sandbox.ast, "parse", should_not_parse)
    checks = verify({"main.py": "x = 1"}, {"main.py": "x = " + "1+" * 650 + "1"})
    assert checks[1]["status"] == "failed"
    assert "嵌套过深" in checks[1]["detail"]


def test_static_checks_do_not_execute_python():
    checks = verify({"main.py": "pass"}, {"main.py": "raise RuntimeError('do not run')"})
    assert statuses(checks) == ["passed"] * 3 + ["skipped"]


def test_container_request_never_includes_host_bind_or_project_command(monkeypatch):
    monkeypatch.setenv("REPOMIND_TEST_IMAGE", "example/python:3.12")
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: "docker")
    updated, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)

    def inspect(args, data):
        assert {
            "--pull=never",
            "--read-only",
            "--network=none",
            "--cap-drop=ALL",
            "--user=65534:65534",
            "--security-opt=no-new-privileges",
            "--memory=128m",
            "--pids-limit=24",
            "--cpus=0.5",
            "--rm",
            "--env=HTTPS_PROXY=",
        } <= set(args)
        assert not any(
            arg.startswith(("-v", "--volume", "--mount", "--privileged")) for arg in args
        )
        assert "example/python:3.12" in args
        assert not any("THRESHOLD_CENTS" in arg for arg in args)
        assert json.loads(data) == updated
        return 0, ".............\nRan 12 tests in 0.001s\n\nOK\n"

    monkeypatch.setattr(sandbox, "_bounded_run", inspect)
    checks = verify(SAMPLE_FILES, updated, run_tests=True)
    assert statuses(checks) == ["passed"] * 4
    assert "12 项" in checks[-1]["detail"]


def test_invalid_image_or_missing_cli_cannot_start_container(monkeypatch):
    monkeypatch.setenv("REPOMIND_TEST_IMAGE", "--no-such-option")
    updated, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    assert "镜像配置无效" in verify(SAMPLE_FILES, updated, run_tests=True)[-1]["detail"]
    monkeypatch.delenv("REPOMIND_TEST_IMAGE")
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: None)
    assert "CLI 不可用" in verify(SAMPLE_FILES, updated, run_tests=True)[-1]["detail"]


@pytest.mark.parametrize(
    ("code", "output", "status"),
    [
        (0, "", "failed"),
        (0, "Ran 0 tests in 0.001s\n\nOK", "failed"),
        (1, "test failed", "failed"),
        (1, 'password="example-for-redaction"', "failed"),
        (124, "timed out", "failed"),
        (125, "daemon failure", "skipped"),
    ],
)
def test_cli_outcomes(monkeypatch, code, output, status):
    monkeypatch.delenv("REPOMIND_TEST_IMAGE", raising=False)
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(sandbox, "_bounded_run", lambda *_args: (code, output))
    updated, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    check = verify(SAMPLE_FILES, updated, run_tests=True)[-1]
    assert check["status"] == status
    assert "example-for-redaction" not in check["detail"]


def test_cli_timeout_requests_targeted_cleanup(monkeypatch):
    monkeypatch.delenv("REPOMIND_TEST_IMAGE", raising=False)
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: "docker")
    calls = []

    def timeout(args, _data):
        calls.append(args[args.index("--name") + 1])
        raise subprocess.TimeoutExpired("docker", sandbox.MAX_SECONDS)

    monkeypatch.setattr(sandbox, "_bounded_run", timeout)
    monkeypatch.setattr(sandbox.subprocess, "run", lambda args, **opts: calls.append(args))
    updated, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    assert verify(SAMPLE_FILES, updated, run_tests=True)[-1]["status"] == "failed"
    assert calls[0].startswith("repomind-check-")
    assert calls[1] == ["docker", "rm", "-f", calls[0]]


def test_cli_reader_limits_output():
    # Only exercise a fixed local pipe, no repository source is passed to this process.
    code, output = sandbox._bounded_run(
        [sys.executable, "-I", "-c", "import sys; sys.stdout.write('x'*50000+'done')"], b""
    )
    assert code == 0
    assert output.endswith("done")
    assert len(output) == sandbox.MAX_OUTPUT_BYTES


@pytest.mark.skipif(
    os.getenv("REPOMIND_VERIFY_SAMPLE") != "1", reason="Docker integration is opt-in"
)
def test_real_docker_patch_and_negative_control():
    updated, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    test = verify(SAMPLE_FILES, updated, run_tests=True)[-1]
    assert test["status"] == "passed", test
    assert "12 项" in test["detail"]
    # The new tests must actually catch the old behavior.
    failing = {**updated, "shop/pricing.py": SAMPLE_FILES["shop/pricing.py"]}
    test = verify(SAMPLE_FILES, failing, run_tests=True)[-1]
    assert test["status"] == "failed", test
    assert "AssertionError" in test["detail"]
