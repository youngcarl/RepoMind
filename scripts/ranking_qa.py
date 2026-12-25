"""Verify search evidence, source links and the script-free ablation report in Chrome."""

import subprocess
import tempfile

from browser_qa import ROOT, serve
from repomind.config import Config


def main():
    out = ROOT / ".local/browser"
    out.mkdir(parents=True, exist_ok=True)
    report = ROOT / "web/public/retrieval-lab.html"
    dist = ROOT / "web/dist"
    assert (dist / "index.html").exists(), "Run npm run build in web"
    assert (dist / report.name).read_bytes() == report.read_bytes(), "Outdated retrieval lab"
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        with serve(Config(database=f"sqlite:///{tmp}/rank.db", embedded=False)) as url:
            subprocess.run(
                ["node", "qa/ranking.cjs", url, out, report], cwd=ROOT, check=True, timeout=100
            )


if __name__ == "__main__":
    main()
