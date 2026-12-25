"""Synthetic checks for the opt-in preservation digest and its protocol."""

import io
import json
import os
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

import pytest

from scripts import oss100_probe_box as probe

PASS = ("pass",) * 3
TESTS = ("x = 1\nassert x",) * 3
HEX = "ad" * 32


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "B", tmp_path)
    repo = tmp_path / "cases" / "demo" / "base.zip"
    wheel = tmp_path / "wheels" / "example" / "empty.whl"
    for path, name, body in ((repo, "demo/sample.py", "x = 1"), (wheel, "empty.py", "pass")):
        path.parent.mkdir(parents=True)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(name, body)
    return {
        "id": "demo",
        "sha256": probe.box.sha(repo.read_bytes()),
        "group": "example",
        "wheels": {wheel.name: probe.box.sha(wheel.read_bytes())},
        "bootstrap": "",
    }


@pytest.mark.parametrize(
    "bad",
    [
        [*PASS],
        [PASS, HEX, "extra"],
        [PASS, True],
        [PASS, 123],
        [PASS, HEX[:-1]],
        [PASS, HEX + "\n"],
        [PASS, HEX.upper()],
        [PASS, "q" * 64],
        [PASS, "a" * 500],
        [["pass", "pass", "assertion"], HEX],
        [["pass", "pass", "other"], None],
        [["pass", "pass"], HEX],
        [["pass", "pass", []], None],
    ],
)
def test_reject_bad_digest_protocol(case, monkeypatch, bad):
    def docker(args, **options):
        return subprocess.CompletedProcess(args, 0, json.dumps(bad).encode())

    monkeypatch.setattr(probe.subprocess, "run", docker)
    run = probe.make_runner(case, observe=True)
    assert run({}, TESTS) == (("error",) * 3, None)
    if bad == [["pass", "pass"], HEX]:
        assert run({}, TESTS[:2]) == (("error",) * 2, None)


def test_opt_in_does_not_change_payload_or_legacy_protocol(case, monkeypatch):
    def docker(args, **options):
        with zipfile.ZipFile(io.BytesIO(options["input"])) as payload:
            assert json.loads(payload.read("input")) == ["", list(TESTS)]
        assert {"--read-only", "--network=none", "--pull=never"}.issubset(args)
        return subprocess.CompletedProcess(args, 0, json.dumps([PASS, HEX]).encode())

    monkeypatch.setattr(probe.subprocess, "run", docker)
    assert probe.make_runner(case, observe=True)({}, TESTS) == (PASS, HEX)
    assert probe.make_runner(case)({}, TESTS) == ("error",) * 3


def test_early_failure_preserves_return_shape(case, monkeypatch):
    monkeypatch.setattr(probe, "_execute", lambda *a, **kw: pytest.fail("launched docker"))
    assert probe.make_runner({}, observe=True)({}, TESTS) == (("error",) * 3, None)
    run = probe.make_runner(case, observe=True)
    assert run({}, TESTS[:1]) == (("invalid",), None)
    assert run({"tests/x.py": "x = 3"}, TESTS) == (("error",) * 3, None)


@pytest.mark.skipif(os.getenv("REPOMIND_PROBE_SMOKE") != "1", reason="opt-in local Docker")
def test_synthetic_preservation_observations(case):
    run = probe.make_runner(case, observe=True)
    early = ("observed = 42\nassert observed", "observed = 'extra'\nassert observed")
    source = "import sample\nobserved = {expr}\nassert sample.x == 1"
    jobs = [
        ("observed = True\nassert not observed", "assertion", None),
        ("observed = 42\nassert 1 / 0", "exception", None),
        ("observed = 42\nassert True", "invalid", None),
        ("import os\nobserved = 42\nassert observed", "invalid", None),
        (TESTS[0], "pass", None),
        ("observed = []\nobserved.append(observed)\nassert observed", "pass", None),
        ("class S(str): pass\nobserved = S('x')\nassert observed", "pass", None),
    ]
    for expr in (
        "float('nan')",
        "float('inf')",
        "(1, 2)",
        "b'bytes'",
        "{1: 1}",
        "'x' * 4097",
        "'雪' * 1500",
        "[1] * 257",
        "[[[[[[[[[1]]]]]]]]]",
        "1 << 257",
    ):
        jobs.append((source.format(expr=expr), "pass", None))
    for expr, encoded in (
        ("{'z': [1, False], 'a': sample.x}", b'{"a":1,"z":[1,false]}'),
        ("{'a': sample.x, 'z': [1, False]}", b'{"a":1,"z":[1,false]}'),
        ("sample.x", b"1"),
        ("True", b"true"),
        ("1.0", b"1.0"),
        ("'1'", b'"1"'),
        ("None", b"null"),
    ):
        jobs.append((source.format(expr=expr), "pass", sha256(encoded).hexdigest()))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda job: run({}, (*early, job[0])), jobs))
    assert results == [(("pass", "pass", state), digest) for _, state, digest in jobs]
    assert run({}, early) == (("pass", "pass"), None)
    assert probe.make_runner(case)({}, early + (early[0],)) == PASS


@pytest.mark.skipif(os.getenv("REPOMIND_PROBE_SMOKE") != "1", reason="opt-in local Docker")
def test_contract_runner_binds_digest_only_to_position_three(case):
    tests = ("import sample\nassert sample.x == 1",) * 2 + (
        "import sample\nobserved=sample.x\nassert observed",
        "import sample\nobserved=3\nassert sample.x == 2",
        "import sample\nobserved='last'\nassert sample.x in (1,2)",
    )
    runner = probe.make_runner(case, observe=True)
    assert runner({}, tests) == (
        ("pass", "pass", "pass", "assertion", "pass"),
        sha256(b"1").hexdigest(),
    )
    assert runner({"sample.py": "x=2"}, tests) == (
        ("assertion", "assertion", "pass", "pass", "pass"),
        sha256(b"2").hexdigest(),
    )
    assert probe.make_runner(case)({}, tests) == ("invalid",) * 5


@pytest.mark.skipif(os.getenv("REPOMIND_PROBE_SMOKE") != "1", reason="opt-in local Docker")
def test_dual_baseline_observations_are_independent(case):
    tests = (
        ("import sample\nassert sample.x",) * 2
        + ("import sample\nobserved=sample.x\nassert observed",)
        + ("import sample\nassert sample.x",) * 3
        + ("import sample\nobserved=[sample.x+2]\nassert observed",)
    )
    runner = probe.make_runner(case, observe=True)
    assert runner({}, tests) == (
        ("pass",) * 7,
        (sha256(b"1").hexdigest(), sha256(b"[3]").hexdigest()),
    )
    assert runner({"sample.py": "x=2"}, tests) == (
        ("pass",) * 7,
        (sha256(b"2").hexdigest(), sha256(b"[4]").hexdigest()),
    )
    assert probe.make_runner(case)({}, tests) == ("invalid",) * 7


@pytest.mark.parametrize(
    "digests", [None, HEX, [HEX], [None, 1], [HEX, None, None], [HEX, HEX.upper()]]
)
def test_dual_protocol_rejects_unbound_observations(case, monkeypatch, digests):
    def docker(args, **opts):
        return subprocess.CompletedProcess(args, 0, json.dumps([["pass"] * 7, digests]).encode())

    monkeypatch.setattr(probe.subprocess, "run", docker)
    assert probe.make_runner(case, observe=True)({}, ("x",) * 7) == (("error",) * 7, (None, None))


@pytest.mark.skipif(os.getenv("REPOMIND_PROBE_SMOKE") != "1", reason="opt-in local Docker")
def test_policy_keeps_control_positions(case):
    runner = probe.make_runner(case, observe=True)
    checks = ["import sample\nassert sample.x"] * 10
    checks[2] = "import sample\nobserved=sample.x\nassert observed==1"
    checks[6] = "import sample\nobserved=[sample.x]\nassert observed"
    checks[9] = "import sample\nobserved=42\nassert sample.x==2"
    assert runner({}, tuple(checks)) == (
        ("pass",) * 9 + ("assertion",),
        (sha256(b"1").hexdigest(), sha256(b"[1]").hexdigest()),
    )
    assert runner({"sample.py": "x=2"}, tuple(checks)) == (
        ("pass", "pass", "assertion") + ("pass",) * 7,
        (None, sha256(b"[2]").hexdigest()),
    )
    assert probe.make_runner(case)({}, tuple(checks)) == ("invalid",) * 10
