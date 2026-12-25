import subprocess

import pytest
from repomind.indexer import ingest

from scripts.snapshot import snapshot


def test_git_snapshot_excludes_dirty_state_and_sensitive_files(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", tmp_path, *args])

    git("init", "-q")
    root = tmp_path / "demo"
    root.mkdir()
    py = root / "cart.py"
    py.write_text("x = 7\n", encoding="utf8")
    (root / ".env").write_text("example=123")
    (root / "credentials.json").write_text("{}")
    git("add", "-f", "demo")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=demo@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "fixture",
    )
    py.write_text("x = 9\n")
    (root / "untracked.py").write_text("not in head")
    out = tmp_path / "demo.zip"
    rev, files = snapshot(tmp_path, out)
    assert rev == git("rev-parse", "HEAD").decode().strip()
    assert ingest(out.read_bytes()) == files == {"demo/cart.py": "x = 7\n"}
    assert py.read_text().strip() == "x = 9"
    with pytest.raises(ValueError):
        snapshot(tmp_path, out)
