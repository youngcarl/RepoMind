import json
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest
from repomind.snapshots import digest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_external_diff.py"
CANONICAL = b"--- a/private.py\n+++ b/private.py\n@@ -1 +1 @@\n-old\n+new\n"
RAW = (b"diff --git a/private.py b/private.py\n" + CANONICAL).replace(b"\n", b"\r\n")


@pytest.fixture
def sample(tmp_path):
    with zipfile.ZipFile(tmp_path / "snapshot.zip", "w") as z:
        z.writestr("git-snapshot/private.py", "old\n")
    (tmp_path / "import.diff").write_bytes(RAW)
    return tmp_path


def run(root, *extra, status=0):
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), "snapshot.zip", "import.diff", *extra],
        cwd=root,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == status, proc
    assert proc.stderr == b""
    return json.loads(proc.stdout)


def test_stdlib_report_without_disclosing_source_or_paths(sample):
    base = digest({"private.py": "old\n"})
    expected = {
        "ok": True,
        "scope": "text-replay",
        "base": base,
        "raw_sha256": sha256(RAW).hexdigest(),
        "patch_sha256": sha256(CANONICAL).hexdigest(),
        "candidate": digest({"private.py": "new\n"}),
        "changed": 1,
    }
    assert run(sample) == expected
    assert run(sample, "--show-paths", "--expect-base", base) == {
        **expected,
        "paths": ["private.py"],
    }
    assert sorted(p.name for p in sample.iterdir()) == ["import.diff", "snapshot.zip"]
    assert run(sample, "--expect-base", "a" * 64, status=1) == {"ok": False, "stage": "base"}


@pytest.mark.parametrize(
    ("name", "payload", "stage"),
    [
        ("snapshot.zip", b"bad", "snapshot"),
        ("import.diff", None, "diff"),
        ("import.diff", b"\xff", "diff"),
        ("import.diff", b"x" * 65537, "diff"),
        ("import.diff", RAW.replace(b"-old", b"-source_private"), "diff"),
    ],
)
def test_report_suppresses_sensitive_validation_details(sample, name, payload, stage):
    if payload is None:
        (sample / name).unlink()
    else:
        (sample / name).write_bytes(payload)
    assert run(sample, status=1) == {"ok": False, "stage": stage}


def test_output_is_canonical_atomic_and_never_overwrites(sample):
    output = sample / "review.patch"
    receipt = run(sample, "--output", output.name)
    assert output.read_bytes() == CANONICAL
    assert sha256(output.read_bytes()).hexdigest() == receipt["patch_sha256"]
    output.write_bytes(b"user data")
    assert run(sample, "--output", output.name, status=1) == {"ok": False, "stage": "output"}
    assert output.read_bytes() == b"user data"
    assert run(sample, "--output", "import.diff", status=1) == {"ok": False, "stage": "output"}
    assert (sample / "import.diff").read_bytes() == RAW
    assert sorted(p.name for p in sample.iterdir()) == [
        "import.diff",
        "review.patch",
        "snapshot.zip",
    ]


@pytest.mark.parametrize("output", ["missing/out.diff", "review.py", "out:alt.patch"])
def test_output_requires_valid_existing_directory_and_patch_suffix(sample, output):
    assert run(sample, "--output", output, status=1) == {"ok": False, "stage": "output"}
    assert sorted(p.name for p in sample.iterdir()) == ["import.diff", "snapshot.zip"]


def test_base_mismatch_never_publishes(sample):
    receipt = run(sample, "--output", "new.patch", "--expect-base", "0" * 64, status=1)
    assert receipt == {"ok": False, "stage": "base"}
    assert not (sample / "new.patch").exists()
