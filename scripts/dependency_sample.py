"""Export a reproducible two-snapshot static-import exercise; standard library only."""

import argparse
import io
import os
import tempfile
import zipfile
from pathlib import Path

BASE = {
    "worker/ingest.py": "import worker.buffer\n",
    "worker/runner.py": "import worker.ingest\n",
    "worker/buffer.py": "import worker.retry\n",
    "worker/retry.py": "MAX_ATTEMPTS = 2\n",
    "rules/receipt.py": "import rules.tariff\n",
    "rules/tariff.py": "import rules.checks\n",
    "rules/checks.py": "import rules.receipt\n",
    "ui/panel.ts": "import './summary';\nexport const panel = 'alerts';\n",
    "ui/summary.ts": "import './panel';\nexport const summary = 'count';\n",
}
HEAD = {
    **{p: s for p, s in BASE.items() if p != "worker/ingest.py"},
    # Both ends of each dependency touching this pure rename stay aligned.
    "worker/startup.py": BASE["worker/ingest.py"],
    "worker/runner.py": "import worker.startup\n",
    # A third worker edge closes the chain into a cycle: three new unordered pairs.
    "worker/retry.py": "import worker.startup\n\nMAX_ATTEMPTS = 2\n",
    # The extra chord inside the unchanged rules component adds zero pairs.
    "rules/receipt.py": "import rules.tariff\nimport rules.checks\n",
    # Breaking the two-module TS cycle separates exactly one pair.
    "ui/panel.ts": "export const panel = 'alerts';\n",
}


def archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for path, source in sorted(files.items()):
            info = zipfile.ZipInfo(path)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, source.encode("utf8"))
    return buf.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir", type=Path, default=Path(__file__).resolve().parents[1] / "release"
    )
    out = parser.parse_args().out_dir
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(out / "imports-before.zip", archive(BASE)), (out / "imports-after.zip", archive(HEAD))]
    # Preflight both paths. Hard-link each complete file; never replace an existing entry.
    for path, data in jobs:
        if path.is_symlink() or (
            path.exists()
            and (
                not path.is_file() or path.stat().st_size != len(data) or path.read_bytes() != data
            )
        ):
            raise SystemExit(f"Refusing to overwrite {path.name}; choose a fresh --out-dir.")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        for path, data in jobs:
            ready = Path(tmp) / path.name
            ready.write_bytes(data)
            try:
                os.link(ready, path)
            except FileExistsError:
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_size != len(data)
                    or path.read_bytes() != data
                ):
                    raise SystemExit(f"Conflicting file: {path.name}") from None
            print(path.name, len(data), "bytes")


if __name__ == "__main__":
    main()
