"""Probe protocol and boundary tests. The optional Docker smoke uses a synthetic repo."""

import io
import json
import os
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts import oss100_probe_box as probe

TESTS = ("from sample import value\nassert value == 2", "import sample\nassert sample.value > 0")


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "B", tmp_path)
    repo = tmp_path / "cases" / "demo" / "base.zip"
    wheel = tmp_path / "wheels" / "example" / "empty.whl"
    for path in (repo, wheel):
        path.parent.mkdir(parents=True)
    with zipfile.ZipFile(repo, "w") as z:
        z.writestr("demo/src/sample.py", "value = 1")
        z.writestr("demo/src/tokens.py", "word = 'demo'")
        for name in ("tests/secret.py", "src/test_demo.py", "src/demo_test.py", "conftest.py"):
            z.writestr("demo/" + name, "raise AssertionError('private')")
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("empty.py", "pass")
    sha = probe.box.sha
    return dict(
        id="demo",
        sha256=sha(repo.read_bytes()),
        group="example",
        wheels={wheel.name: sha(wheel.read_bytes())},
        bootstrap="",
    )


def test_allowlisted_inputs_and_docker_flags(case, monkeypatch):
    class Fields:
        def __getitem__(self, key):
            if key not in case:
                pytest.fail("unexpected field")
            return case[key]

    monkeypatch.setenv("REPOMIND_TEST_IMAGE", "untrusted")
    monkeypatch.setenv("SYNTHETIC_SECRET", "private")

    def docker(args, **options):
        assert probe.box.IMAGE in args
        assert {
            "--network=none",
            "--pull=never",
            "--cap-drop=ALL",
            "--read-only",
            "--user=65534:65534",
            "--rm",
        }.issubset(args)
        assert not set(args).intersection({"-v", "--mount", "-e", "--env"})
        assert "SYNTHETIC_SECRET" not in options["env"]
        assert b"private" not in options["input"]
        with zipfile.ZipFile(io.BytesIO(options["input"])) as payload:
            assert set(payload.namelist()) == {
                "repo/src/sample.py",
                "repo/src/tokens.py",
                "wheels/empty.whl",
                "input",
            }
            assert payload.read("repo/src/sample.py") == b"value=2"
            assert json.loads(payload.read("input")) == ["", list(TESTS)]
        return subprocess.CompletedProcess(args, 0, b'["pass","pass"]')

    monkeypatch.setattr(probe.subprocess, "run", docker)
    assert probe.make_runner(Fields())({"src/sample.py": "value=2"}, TESTS) == ("pass", "pass")


@pytest.mark.parametrize(
    "path",
    [
        "../sample.py",
        "src/missing.py",
        "src/test_demo.py",
        "tests/secret.py",
        "src/demo_test.py",
        "src/sample.txt",
        "conftest.py",
        "/src/sample.py",
        "src/../src/sample.py",
        "src\\sample.py",
    ],
)
def test_overlay_rejected_before_docker(case, path, monkeypatch):
    monkeypatch.setattr(probe, "_execute", lambda *_: pytest.fail("launched Docker"))
    assert probe.make_runner(case)({path: "value=3"}, TESTS) == ("error", "error")


def test_unpinned_and_unknown_bootstrap(case, monkeypatch):
    monkeypatch.setattr(probe, "_execute", lambda *_: pytest.fail("launched Docker"))
    for changes in [
        {"sha256": "wrong"},
        {"wheels": {"empty.whl": "wrong"}},
        {"bootstrap": "raise AssertionError"},
        {"id": ".."},
        {"group": "../example"},
    ]:
        assert probe.make_runner(case | changes)({}, TESTS) == ("error", "error")


def test_timeout_cleanup_and_malformed_response(case, monkeypatch):
    calls = []

    def docker(args, **opts):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, 45)
        return subprocess.CompletedProcess(args, 0, b'["pass","not a valid verdict"]')

    monkeypatch.setattr(probe.subprocess, "run", docker)
    run = probe.make_runner(case)
    assert run({}, TESTS) == ("error", "error")
    assert calls[1] == ["docker", "rm", "-f", calls[0][3]]
    assert run({}, TESTS) == ("error", "error")
    assert calls[2][3] != calls[0][3]


@pytest.mark.skipif(os.getenv("REPOMIND_PROBE_SMOKE") != "1", reason="opt-in local Docker")
def test_synthetic_docker(case):
    run = probe.make_runner(case)
    jobs = [
        ({}, TESTS, ("assertion", "pass")),
        ({"src/sample.py": "value=2"}, TESTS, ("pass", "pass")),
        (
            {},
            ("def test_a():\n    assert False", "assert True", "raise SystemExit(0)\nassert False"),
            ("invalid",) * 3,
        ),
        (
            {},
            ("assert (", "import missing\nassert False", "assert 1/0"),
            ("invalid", "invalid", "exception"),
        ),
        (
            {},
            (
                "import sample\nsample.value = 4\nassert sample.value == 4",
                "import sample\nassert sample.value == 1",
                "import tests\nassert False",
            ),
            ("pass", "pass", "invalid"),
        ),
        ({"src/sample.py": "import os; os._exit(0)"}, TESTS, ("invalid",) * 2),
        (
            {},
            ("while True: pass\nassert False", "import os\nassert os.getcwd()"),
            ("error", "invalid"),
        ),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda job: run(*job[:2]), jobs))
    assert results == [job[-1] for job in jobs]
