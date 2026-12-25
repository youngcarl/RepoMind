"""Independent Git interoperability oracle. No caller-supplied files or Git state."""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from repomind import materialize
from repomind.external_diff import normalize


@pytest.mark.skipif(shutil.which("git") is None, reason="Git CLI required for import oracle")
@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
def test_git_external_diff_ingestion_and_cached_replay(tmp_path, algorithm):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_CEILING_DIRECTORIES=str(tmp_path.parent),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ATTR_NOSYSTEM="1",
        LC_ALL="C",
    )

    def git(*args, payload=None):
        return subprocess.run(
            ["git", "-c", "core.autocrlf=false", *args],
            input=payload,
            check=True,
            capture_output=True,
            timeout=10,
            cwd=tmp_path,
            env=env,
        ).stdout

    try:
        git("init", "-q", "--template=", f"--object-format={algorithm}")
    except subprocess.CalledProcessError as exc:
        if b"unknown option" in exc.stderr or b"unknown hash algorithm" in exc.stderr:
            if algorithm == "sha256":
                pytest.skip("Git lacks SHA-256 object support")
            git("init", "-q", "--template=")
        else:
            raise

    before = {
        "计算 box.py": "def sample():\n    # 初值\n    x = 3\n    return x\n",
        "empty.py": "",
        "keep.md": "removed text",
        "a b/c.py": "-- a/fake.py\n++ b/fake.py\na\nb\nc\nlast",
    }
    after = {
        "计算 box.py": before["计算 box.py"].replace("x = 3", "x = 4"),
        "empty.py": "value = True",
        "keep.md": "",
        "a b/c.py": "new\na\nb\nc\nupdated\n",
    }

    def write(files):
        for name, body in files.items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body.encode())

    write(before)
    git("add", "--all")
    write(after)
    canonical = set()
    for flags in (
        [],
        ["--full-index", "-U0"],
        ["--no-prefix", "-U1"],
        ["--diff-algorithm=histogram", "-U8"],
    ):
        raw = git("diff", "--no-ext-diff", "--no-textconv", *flags)
        result = normalize(before, raw.decode())
        assert result.paths == sorted(before)
        assert result.updated == after
        assert materialize.apply_patch(before, result.patch) == after
        canonical.add(result.patch)
    assert len(canonical) == 1
    git("apply", "--cached", "--whitespace=nowarn", "-", payload=canonical.pop().encode())
    assert git("diff", "--no-ext-diff", "--no-textconv") == b""
