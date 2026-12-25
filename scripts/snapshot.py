"""Package a chosen local Git HEAD. No checkout, worktree edits, untracked files or network."""

import argparse
import io
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from repomind.indexer import MAX_ARCHIVE_BYTES, MAX_FILE_BYTES, ingest, is_safe_path  # noqa: E402


def git(root, *args):
    env = os.environ.copy()
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(k, None)
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(
        ["git", "-C", root, *args], env=env, stdout=subprocess.PIPE, check=True, timeout=15
    ).stdout


def snapshot(root: Path, out: Path):
    if out.exists() or out.suffix.lower() != ".zip":
        raise ValueError("请选择尚不存在的 .zip 路径，避免覆盖文件。")
    rev = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    # Interrogate blob sizes before materializing bytes. No git filters, symlinks or submodules.
    entries = git(root, "ls-tree", "-r", "-l", "-z", rev).split(b"\0")
    selected = []
    total = 0
    for raw in entries:
        if not raw:
            continue
        metadata, path = raw.split(b"\t", 1)
        mode, kind, oid, size = metadata.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            continue
        name = path.decode("utf-8")

        if int(size) > MAX_FILE_BYTES or not is_safe_path(name):
            continue
        total += int(size)
        if total > MAX_ARCHIVE_BYTES or len(selected) >= 600:
            raise ValueError("当前提交过大，请缩小范围后导入。")
        selected.append((name, oid.decode("ascii")))
    rawzip = io.BytesIO()
    with zipfile.ZipFile(rawzip, "w") as z:
        for name, oid in selected:
            z.writestr("git-snapshot/" + name, git(root, "cat-file", "blob", oid))
    files = ingest(rawzip.getvalue())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        temp = Path(tmp) / "commit.zip"
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
            for path, source in sorted(files.items()):
                z.writestr("git-snapshot/" + path, source)
        if temp.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("快照超过导入限制")
        os.link(temp, out)
    print(f"{rev} · {len(files)} files · {out}")
    print("Review included files before uploading; secret screening is best effort.")
    return rev, files


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("repo", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    snapshot(args.repo.resolve(strict=True), args.out.absolute())
