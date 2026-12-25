import json
import zipfile

import pytest
from repomind import sandbox

from scripts import change_gate as cli


def sample(path, old="x=1\n", new="x=2\n"):
    files = {"实现.py": old}
    base = path / "base.zip"
    patch = path / "change.patch"
    with zipfile.ZipFile(base, "w") as archive:
        archive.writestr("实现.py", old)
    patch.write_bytes(sandbox._patch(files, {"实现.py": new})[1].encode())
    return ["--base", str(base), "--patch", str(patch)]


@pytest.mark.parametrize(
    "new,verdict,status",
    [("x=3\n", "pass", 0), ("x=3 # noqa\n", "review", 1), ("return 42\n", "block", 1)],
)
def test_canonical_apply_and_ci_exit(tmp_path, capsys, new, verdict, status):
    args = sample(tmp_path, new=new)
    assert cli.main(args) == status
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == verdict and report["input"] == "patch"
    assert report["changed"] == ["实现.py"] and report["source_files"] == 1


def test_invalid_input_never_echoes_user_data(tmp_path, capsys):
    args = sample(tmp_path)
    for data in (b"PRIVATE_CANARY", b"\x80", b"X" * 65537, b""):
        (tmp_path / "change.patch").write_bytes(data)
        assert cli.main(args) == 2
        assert json.loads(capsys.readouterr().out) == {
            "schema": "repomind.gate-error/v1",
            "code": "invalid_input",
        }
    assert cli.main(["--base", "PRIVATE_CANARY"]) == 2
    captured = capsys.readouterr()
    assert "PRIVATE_CANARY" not in captured.out + captured.err


def test_policy_enforcement(tmp_path, capsys):
    args = sample(tmp_path)
    policy = tmp_path / "policy.json"
    policy.write_bytes('{"schema":"repomind.gate-policy/v1","block_paths":["实现.py"]}'.encode())
    assert cli.main([*args, "--policy", str(policy)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "block"
    policy.write_bytes(b'{"schema":"unknown"}')
    assert cli.main([*args, "--policy", str(policy)]) == 2


def test_verified_handoff_is_reassessed_not_trusted(tmp_path, capsys):
    from api.tests.test_handoff_check import CANARY, fixture

    path = tmp_path / "handoff.zip"
    path.write_bytes(fixture())
    args = ["--handoff", str(path)]
    assert cli.main(args) == 0
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert CANARY not in raw
    assert report["input"] == "handoff" and report["authenticated"] is False
    assert report["executed_tests"] is False
    assert cli.main([*args, "--expect-base", report["base_revision"]]) == 0
    assert json.loads(capsys.readouterr().out)["expectations"] == ["base"]
    assert cli.main([*args, "--patch", str(path)]) == 2
    path.write_bytes(fixture(legacy=True))
    assert cli.main(args) == 2


@pytest.mark.parametrize("key", ["base", "patch", "result", "archive", "policy"])
def test_expected_hash_cannot_be_overridden(tmp_path, capsys, key):
    args = sample(tmp_path)
    flag = "--expect-" + key
    assert cli.main([*args, flag, "0" * 64]) == 2
    assert cli.main([*args, flag, "0" * 64, flag, "f" * 64]) == 2
    assert "0" * 64 not in capsys.readouterr().out


def test_sarif_relative_uri_and_before_line(tmp_path, capsys):
    args = sample(tmp_path, old="def public(): pass\n", new="x=1 # noqa\nx=2 # noqa\n")
    assert cli.main([*args, "--format", "sarif"]) == 1
    raw = capsys.readouterr().out
    assert "public" not in raw and "# noqa" not in raw and str(tmp_path) not in raw
    data = json.loads(raw)
    assert data["version"] == "2.1.0"
    run = data["runs"][0]
    assert run["properties"]["verdict"] == "review"
    assert len(run["tool"]["driver"]["rules"]) == 2
    assert len(run["results"]) == 3
    for row in run["results"]:
        loc = row["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"]["uri"] == "%E5%AE%9E%E7%8E%B0.py"
        assert row["level"] == "warning"
        if row["ruleId"] == "API_REMOVED":
            assert "region" not in loc and row["properties"] == {"line": 1, "side": "before"}
        else:
            assert loc["region"]["startLine"] == row["properties"]["line"]


def test_sarif_exit_status_and_errors(tmp_path, capsys):
    args = sample(tmp_path, new="return 2")
    assert cli.main([*args, "--format", "sarif"]) == 1
    run = json.loads(capsys.readouterr().out)["runs"][0]
    assert run["results"][0]["level"] == "error"
    assert cli.main(["--format", "sarif"]) == 2
    assert "runs" not in json.loads(capsys.readouterr().out)


def test_isolated_interpreter_controls(tmp_path):
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-I", cli.__file__, "--self-test"],
        cwd=tmp_path,
        capture_output=True,
        timeout=45,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["ok"] is True and report["schema"] == "repomind.gate-controls/v1"
    assert [c["verdict"] for c in report["controls"]] == ["pass", "review", "block", "block"]


def test_no_accidental_selftest_in_ci(tmp_path, capsys):
    assert cli.main(["--self-test", *sample(tmp_path)]) == 2
    assert "controls" not in json.loads(capsys.readouterr().out)


def test_gitlab_report_stable_and_file_level_on_removal(tmp_path, capsys):
    for new, status in [("x=3\n", 0), ("x = 7 # noqa\n", 1), ("not valid (!\n", 1)]:
        args = sample(tmp_path, new=new)
        assert cli.main(args + ["--format", "gitlab"]) == status
        items = json.loads(capsys.readouterr().out)
        assert isinstance(items, list) and bool(items) == bool(status)
        if status:
            assert items[0]["location"] == {"path": "实现.py", "lines": {"begin": 1}}
            assert len(items[0]["fingerprint"]) == 64
    args = sample(tmp_path, old="\ndef public(): pass\n", new="x=3\n")
    runs = []
    for _ in range(2):
        assert cli.main(args + ["--format", "gitlab"]) == 1
        runs.append(json.loads(capsys.readouterr().out))
    assert runs[0] == runs[1]
    issue = runs[0][0]
    assert "基线第 2 行" in issue["description"]
    assert issue["location"]["lines"]["begin"] == 1 and issue["severity"] == "major"


def test_gitlab_unique_findings_and_truncation():
    from repomind.change_gate_gitlab import render

    finding = dict(code="RULE", message="说明", path="a.py", severity="block", side="after", line=3)
    rows = render(dict(findings=[finding, finding], omitted=7, changed=["a.py"]))
    assert len({x["fingerprint"] for x in rows}) == 3
    assert rows[0]["severity"] == "blocker" and rows[-1]["check_name"] == "repomind/OMITTED"


def test_git_diff_directly_from_ci_job(tmp_path, capsys):
    from hashlib import sha256

    args = sample(tmp_path, new="x=3 # noqa\n")
    patch = (tmp_path / "change.patch").read_bytes()
    raw = "diff --git a/实现.py b/实现.py\r\n".encode() + patch.replace(b"\n", b"\r\n")
    diff = tmp_path / "raw.diff"
    diff.write_bytes(raw)
    direct = args[:2] + ["--git-diff", str(diff)]
    assert (
        cli.main(
            direct
            + ["--expect-raw", sha256(raw).hexdigest(), "--expect-patch", sha256(patch).hexdigest()]
        )
        == 1
    )
    report = json.loads(capsys.readouterr().out)
    assert report["input"] == "git-diff" and report["expectations"] == ["patch", "raw"]
    assert report["verdict"] == "review" and report["raw_sha256"] != report["patch_sha256"]
    assert cli.main(direct + ["--format", "gitlab"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["severity"] == "major"
    assert cli.main(direct + ["--format", "sarif"]) == 1
    assert json.loads(capsys.readouterr().out)["version"] == "2.1.0"
    for bad in (
        direct + ["--expect-raw", "0" * 64],
        direct + args[-2:],
        args + ["--expect-raw", "1" * 64],
        direct + ["--expect-intake", "0" * 64],
        direct + ["--handoff", "bad.zip"],
    ):
        assert cli.main(bad) == 2
        assert json.loads(capsys.readouterr().out)["code"] == "invalid_input"
