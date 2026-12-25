"""Exercise the real standard-library archive exporter, including reruns and collision policy."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from repomind.dependency_delta import compare
from repomind.indexer import build_index, ingest
from repomind.snapshots import Snapshot, digest

from scripts.dependency_sample import BASE, HEAD

ROOT = Path(__file__).resolve().parents[2]
NAMES = ["imports-before.zip", "imports-after.zip"]


def export(where):
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(ROOT / "scripts/dependency_sample.py"),
            "--out-dir",
            str(where),
        ],
        cwd=where.parent,
        capture_output=True,
        timeout=15,
    )


def test_clean_and_concurrent_rerun_with_real_index(tmp_path):
    folder = tmp_path / "静态 图"
    with ThreadPoolExecutor(max_workers=4) as pool:
        attempts = list(pool.map(export, [folder] * 4))
    assert all(r.returncode == 0 for r in attempts)
    assert sorted(p.name for p in folder.iterdir()) == sorted(NAMES)

    def load(name, expected):
        data = ingest((folder / name).read_bytes())
        assert data == expected
        return Snapshot(name, name, digest(data), data, build_index(data))

    result = compare(load(NAMES[0], BASE), load(NAMES[1], HEAD))
    assert result["renamed"] == 1
    assert result["added"]["edge_count"] == 2 and result["removed"]["edge_count"] == 1
    assert result["added"]["cycles"] == [
        dict(
            size=3,
            pairs=3,
            loop=["worker/retry.py", "worker/startup.py", "worker/buffer.py", "worker/retry.py"],
        )
    ]
    assert result["removed"]["cycles"] == [
        dict(size=2, pairs=1, loop=["ui/panel.ts", "ui/summary.ts", "ui/panel.ts"])
    ]


@pytest.mark.parametrize("name", NAMES)
def test_existing_unrelated_file_is_left_untouched(tmp_path, name):
    folder = tmp_path / "existing"
    folder.mkdir()
    p = folder / name
    p.write_bytes(b"custom")
    r = export(folder)
    assert r.returncode != 0 and b"Refusing to overwrite" in r.stderr
    assert list(folder.iterdir()) == [p] and p.read_bytes() == b"custom"
