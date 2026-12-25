"""Build a source-free comparison report from two ZIPs. No database or model required."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from repomind import comparison, comparison_report, indexer  # noqa: E402
from repomind.snapshots import Snapshot, digest  # noqa: E402


def read_snapshot(path: Path, side: str) -> Snapshot:
    if not path.is_file():
        raise ValueError(f"{side}: input must be a regular ZIP file")
    with path.open("rb") as f:
        data = f.read(indexer.MAX_ARCHIVE_BYTES + 1)
    files = indexer.ingest(data)
    revision = digest(files)
    name = path.stem[:90]
    return Snapshot(
        id=digest([side, name, revision])[:32],
        name=name,
        revision=revision,
        files=files,
        graph=indexer.build_index(files),
    )


def generate(base: Path, head: Path, out: Path) -> dict:
    if out.suffix.lower() != ".zip" or out.exists():
        raise ValueError("Choose a new .zip file; existing files will not be replaced.")
    a, b = read_snapshot(base, "base"), read_snapshot(head, "head")
    result = comparison.compare(a, b)
    blob = comparison_report.pack(result)
    out.parent.mkdir(exist_ok=True, parents=True)
    # Link only once the entire file exists; another writer cannot be overwritten.
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        ready = Path(scratch) / "complete.zip"
        ready.write_bytes(blob)
        os.link(ready, out)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = generate(args.base, args.head, args.out)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {"counts": report["counts"], "candidate_tests": len(report["tests"])},
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
