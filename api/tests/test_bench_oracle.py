"""The behavioral oracle is fail-closed, opt-in and limited to built-in data."""

from __future__ import annotations

import ast
import inspect
import json
import os
import subprocess

import pytest
from repomind import sandbox

from scripts.agentbench import oracle
from scripts.agentbench.cases import CASES

CASE = CASES[0]
PRIVATE = "stderr-not-for-report"


def _matrix():
    _, expected = oracle._fixture(CASE.slug)
    return {
        version: {**expected, "visible_failed": 0, "hidden_failed": count}
        for version, count in (("baseline", 2), ("gold", 0), ("near_miss", 1))
    }


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("REPOMIND_VERIFY_SAMPLE", "1")
    monkeypatch.setenv("REPOMIND_TEST_IMAGE", "fixture/python:3.12")
    monkeypatch.setattr(oracle.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(sandbox, "_bounded_run", lambda *_: pytest.fail("unexpected Docker call"))
    monkeypatch.setattr(
        oracle.subprocess, "run", lambda *_args, **_kw: pytest.fail("host execution")
    )


def test_explicit_opt_in_required(monkeypatch):
    monkeypatch.delenv("REPOMIND_VERIFY_SAMPLE", raising=False)
    monkeypatch.setattr(
        oracle.shutil, "which", lambda _: pytest.fail("checked docker despite opt-out")
    )
    with pytest.raises(RuntimeError, match="REPOMIND_VERIFY_SAMPLE"):
        oracle.run_oracle(CASE.slug)


@pytest.mark.parametrize(
    "slug", ["", "../repo", {"main.py": "external"}, None, "https://fixture.invalid"]
)
def test_only_a_known_slug_can_be_run(enabled, slug):
    assert list(inspect.signature(oracle.run_oracle).parameters) == ["slug"]
    with pytest.raises(RuntimeError, match="内置"):
        oracle.run_oracle(slug)


def test_all_builtin_payloads_keep_suites_separate():
    assert len(CASES) == len({case.slug for case in CASES})
    for case in CASES:
        data, sizes = oracle._fixture(case.slug)
        payload = json.loads(data)
        assert sizes["visible"] > 0 and sizes["hidden"] >= 3
        assert all(not path.startswith("tests/") for path in payload["sources"])
        assert payload["suites"]["hidden"] == {"tests/test_oracle_hidden.py": case.hidden}
        assert case.hidden not in payload["suites"]["visible"].values()
        assert all(path.startswith("tests/test_") for path in payload["suites"]["visible"])
        base = case.files[case.target]
        assert payload["variants"] == {
            "baseline": base,
            "gold": base.replace(case.before, case.after, 1),
            "near_miss": base.replace(case.before, case.near_miss, 1),
        }


def test_static_manifest_without_host_imports():
    source = "raise AssertionError('not safe to import')\nclass Example:\n    def test_example(self): pass\n"
    tests = {"tests/test_sample.py": source}
    assert oracle._expected_ids(tests) == ["test_sample.Example.test_example"]
    with pytest.raises(ValueError):
        oracle._expected_ids({"tests/test_sample.py": source + source})
    with pytest.raises(ValueError):
        oracle._expected_ids({})
    with pytest.raises(ValueError):
        oracle._expected_ids({"tests/test_sample.py": "pass"})
    with pytest.raises(ValueError):
        oracle._expected_ids({"tests/test_sample.py": source + "def test_uncollected(): pass\n"})


def test_one_restricted_docker_invocation_and_no_source_in_arguments(enabled, monkeypatch):
    calls = []
    expected = _matrix()

    def pretend(args, data):
        calls.append(args)
        assert {
            "--network=none",
            "--pull=never",
            "--cap-drop=ALL",
            "--read-only",
            "--user=65534:65534",
            "--security-opt=no-new-privileges",
            "--ulimit=core=0:0",
            "--log-driver=none",
            "--pids-limit=24",
            "--cpus=0.5",
            "--memory=128m",
            "--memory-swap=128m",
            "--rm",
            "--env=HTTPS_PROXY=",
            "--env=HTTP_PROXY=",
        }.issubset(args)
        assert not any(part.startswith(("-v", "--mount", "--privileged")) for part in args)
        assert args[-5:-1] == ["fixture/python:3.12", "-I", "-B", "-c"]
        assert CASE.hidden not in " ".join(args)
        assert CASE.files[CASE.target] not in " ".join(args)
        assert json.loads(data)["target"] == CASE.target
        # Parsing fixed bootstrap strings is inert. Never run a program from the fixture here.
        ast.parse(args[-1])
        ast.parse(oracle._CHILD)
        return 0, json.dumps(expected, sort_keys=True) + "\n"

    monkeypatch.setattr(sandbox, "_bounded_run", pretend)
    assert oracle.run_oracle(CASE.slug) == expected
    assert len(calls) == 1


@pytest.mark.parametrize("code", [1, 2, 124, 125, 126, 127, 137, -1, 0])
def test_missing_results_and_docker_errors_are_sanitized(enabled, monkeypatch, code):
    monkeypatch.setattr(sandbox, "_bounded_run", lambda *_: (code, PRIVATE))
    with pytest.raises(RuntimeError) as error:
        oracle.run_oracle(CASE.slug)
    assert PRIVATE not in str(error.value)


@pytest.mark.parametrize(
    "problem", ["missing", "duplicate", "extra", "bool", "negative", "omit", "excess"]
)
def test_matrix_never_silently_omits_a_test(enabled, monkeypatch, problem):
    matrix = _matrix()
    row = matrix["gold"]
    if problem == "missing":
        del matrix["near_miss"]
    if problem == "extra":
        row["stderr"] = PRIVATE
    if problem == "bool":
        row["hidden_failed"] = False
    if problem == "negative":
        row["visible_failed"] = -1
    if problem == "omit":
        row["hidden"] -= 1
    if problem == "excess":
        row["visible_failed"] = row["visible"] + 1
    output = json.dumps(matrix, sort_keys=True)
    if problem == "duplicate":
        output = '{"gold": {}, ' + output[1:]
    monkeypatch.setattr(sandbox, "_bounded_run", lambda *_: (0, output))
    with pytest.raises(RuntimeError, match="不完整"):
        oracle.run_oracle(CASE.slug)


def test_missing_cli_and_invalid_image_fail_closed(enabled, monkeypatch):
    monkeypatch.setenv("REPOMIND_TEST_IMAGE", "--image-option")
    with pytest.raises(RuntimeError, match="镜像配置"):
        oracle.run_oracle(CASE.slug)
    monkeypatch.delenv("REPOMIND_TEST_IMAGE")
    monkeypatch.setattr(oracle.shutil, "which", lambda _: None)
    with pytest.raises(RuntimeError, match="Docker CLI"):
        oracle.run_oracle(CASE.slug)


def test_cli_exception_has_no_stderr(enabled, monkeypatch):
    def broken(*_args):
        raise OSError(PRIVATE)

    monkeypatch.setattr(sandbox, "_bounded_run", broken)
    with pytest.raises(RuntimeError) as error:
        oracle.run_oracle(CASE.slug)
    assert PRIVATE not in str(error.value)


def test_timeout_only_cleans_own_named_container(enabled, monkeypatch):
    calls = []

    def timeout(command, data):
        calls.append(command[command.index("--name") + 1])
        raise subprocess.TimeoutExpired(PRIVATE, sandbox.MAX_SECONDS)

    monkeypatch.setattr(sandbox, "_bounded_run", timeout)
    monkeypatch.setattr(oracle.subprocess, "run", lambda cmd, **kwargs: calls.append(cmd))
    with pytest.raises(RuntimeError, match="总时限"):
        oracle.run_oracle(CASE.slug)
    assert calls[0].startswith("repomind-oracle-")
    assert calls[1] == ["docker", "rm", "-f", calls[0]]


@pytest.mark.skipif(
    os.getenv("REPOMIND_VERIFY_SAMPLE") != "1", reason="Docker oracle requires opt-in"
)
def test_real_container_exercises_visible_and_held_out_assertions():
    result = oracle.run_oracle(CASE.slug)
    assert result["baseline"]["hidden_failed"] > 0
    assert result["gold"]["hidden_failed"] == 0
    assert result["near_miss"]["hidden_failed"] > 0
    assert all(row["visible_failed"] == 0 for row in result.values())
    assert all(row["visible"] > 0 and row["hidden"] >= 3 for row in result.values())
