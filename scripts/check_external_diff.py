"""Preflight a local source ZIP + external Git diff offline; does not verify behavior."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from hashlib import sha256
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from repomind import external_diff, indexer, materialize, sandbox  # noqa: E402
from repomind.snapshots import digest  # noqa: E402


def _read(path: Path, limit: int) -> bytes:
    if not path.is_file():
        raise OSError
    with path.open("rb") as fh:
        return fh.read(limit + 1)


def _publish(output: Path, patch: bytes):
    """Publish only complete data at a new pathname, never replace an existing file."""
    if output.suffix.lower() not in {".patch", ".diff"} or ":" in output.name:
        raise ValueError
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "canonical"
        staged.write_bytes(patch)
        staged.chmod(0o600)
        # An existing file (including a dangling symlink) makes the link fail.
        # A filesystem without hard links must also fail closed.
        os.link(staged, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("snapshot", type=Path, help="基线源码 ZIP")
    parser.add_argument("diff", type=Path, help="外部 UTF-8 补丁")
    parser.add_argument("--expect-base", help="要求与指定的 RepoMind 快照摘要一致")
    parser.add_argument("--show-paths", action="store_true", help="显示变更路径，默认隐藏")
    parser.add_argument("--output", type=Path, help="导出规范补丁到未使用的 .diff 或 .patch 路径")
    args = parser.parse_args(argv)
    stage = "snapshot"
    try:
        files = indexer.ingest(_read(args.snapshot, indexer.MAX_ARCHIVE_BYTES))
        base = digest(files)
        stage = "base"
        if args.expect_base is not None and args.expect_base != base:
            raise ValueError
        stage = "diff"
        raw = _read(args.diff, sandbox.MAX_PATCH_BYTES)
        result = external_diff.normalize(files, raw.decode("utf-8"))
        stage = "replay"
        if result.updated != materialize.apply_patch(files, result.patch):
            raise ValueError
        patch = result.patch.encode("utf-8")
        if args.output is not None:
            stage = "output"
            _publish(args.output, patch)
    except (OSError, ValueError):
        print(json.dumps({"ok": False, "stage": stage}))
        return 1

    report = {
        "ok": True,
        "scope": "text-replay",
        "base": base,
        "raw_sha256": sha256(raw).hexdigest(),
        "patch_sha256": sha256(patch).hexdigest(),
        "candidate": digest(result.updated),
        "changed": len(result.paths),
    }
    if args.show_paths:
        report["paths"] = result.paths
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
