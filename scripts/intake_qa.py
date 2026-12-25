"""Exercise the production UI, then verify its real ZIP with an isolated stdlib process."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from browser_qa import ROOT, serve
from repomind.config import Config


def main():
    assert (ROOT / "web/dist/index.html").is_file(), "Build web/ before running QA"
    out = ROOT / ".local/intake-qa"
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=out) as folder:
        tmp = Path(folder)
        cfg = Config(
            database="sqlite:///" + (tmp / "demo.db").as_posix(), demo=True, embedded=False
        )
        with serve(cfg) as url:
            subprocess.run(["node", "qa/intake.cjs", url, tmp], check=True, cwd=ROOT, timeout=100)
        expected = json.loads((tmp / "expected.json").read_bytes())
        args = [
            sys.executable,
            "-I",
            "-S",
            "scripts/verify_handoff.py",
            tmp / "review.zip",
            "--json",
        ]
        for key, value in expected.items():
            args.extend(["--expect-" + key, value])
        report = json.loads(subprocess.check_output(args, cwd=ROOT))
        assert report["ok"] and report["expectations"] == sorted(expected)
        assert not report["executed_tests"] and not report["authenticated"]
        assert report["intake"]["producer"] == "cursor"
        for name in ("preview-390.jpg", "preview-1280.jpg", "review.zip", "expected.json"):
            (tmp / name).replace(out / name)
    print("Browser QA: blocked invalid patch, 2 widths, 1 reviewed ZIP, 5 verified anchors")


if __name__ == "__main__":
    main()
