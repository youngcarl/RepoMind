"""Measure cold bundles, lazy module reuse and recovery on a local demo build."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from browser_qa import ROOT, serve
from repomind.config import Config
from transplant_qa import persisted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/delivery-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "demo.db"
        cfg = Config(database="sqlite:///" + db.as_posix(), embedded=False, demo=True)
        with serve(cfg) as origin:
            before = persisted(db)
            subprocess.run(
                ["node", "qa/delivery.cjs", origin, tmp],
                cwd=ROOT,
                check=True,
                timeout=120,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert before == persisted(db), "Read-only browser flow modified the workspace"
        report = Path(tmp) / "delivery.json"
        result = json.loads(report.read_bytes())
        assert result["1280"]["cold"] == result["390"]["cold"]
        for screenshot in Path(tmp).glob("delivery-*.jpg"):
            screenshot.replace(out / screenshot.name)
        report.replace(out / report.name)
    print(f"Both viewports matched. Database unchanged. Report: {out / 'delivery.json'}")


if __name__ == "__main__":
    main()
