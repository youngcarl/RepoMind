import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.compare_snapshots import generate


def create(path, src):
    with ZipFile(path, "w") as z:
        z.writestr("service.py", src)
        z.writestr(".env", "not_in_archive")
        z.writestr("tests/test_s.py", "from service import inc\n")


def test_cli_without_running_service(tmp_path):
    left, right = tmp_path / "baseline 甲.zip", tmp_path / "next.zip"
    create(left, "def inc(a): return a\n")
    create(right, "def inc(a): return a+1\n")
    out = tmp_path / "reports" / "delta.zip"
    cli = Path(__file__).resolve().parents[2] / "scripts" / "compare_snapshots.py"
    result = subprocess.run(
        [sys.executable, "-I", "-S", cli, left, right, "--out", out],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    counts = json.loads(result.stdout)
    assert counts["counts"]["modified"] == 1 and counts["candidate_tests"] == 1
    with ZipFile(out) as z:
        blob = z.read("comparison.json")
        assert b"def inc" not in blob
        assert json.loads(blob)["tests"] == ["tests/test_s.py"]
    second = tmp_path / "again.zip"
    generate(left, right, second)
    assert second.read_bytes() == out.read_bytes()
    with pytest.raises(ValueError, match="existing"):
        generate(left, right, out)
    assert out.read_bytes() == second.read_bytes()


def test_cli_no_partial_file_on_error(tmp_path):
    bad = tmp_path / "bad.zip"
    good = tmp_path / "good.zip"
    out = tmp_path / "no.zip"
    create(good, "x=1")
    bad.write_bytes(b"not a zip")
    with pytest.raises(ValueError):
        generate(good, bad, out)
    assert not out.exists()
