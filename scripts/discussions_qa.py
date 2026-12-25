"""Exercise a review with two independent browser contexts, no inference."""

import json
import subprocess
import tempfile
import zipfile

from browser_qa import ROOT, serve
from repomind.config import Config


def main():
    out = ROOT / ".local/browser"
    out.mkdir(exist_ok=True, parents=True)
    assert (ROOT / "web/dist/index.html").exists()
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        cfg = Config(database=f"sqlite:///{tmp}/review.db", embedded=False)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/discussions.cjs", url, out], check=True, cwd=ROOT, timeout=95
            )
        with zipfile.ZipFile(out / "reviewed.zip") as bundle:
            meta = json.loads(bundle.read("verification.json"))
            assert meta["review"]["thread_revision"] == 3
            assert meta["discussions"] == {
                "revision": 3,
                "resolved": [{"path": "shop/pricing.py", "side": "new", "line": 7}],
            }
            assert "已解决 1 条行讨论" in bundle.read("PR.md").decode()
            for name in bundle.namelist():
                text = bundle.read(name).decode()
                assert "边界值分别" not in text and "覆盖了三个金额" not in text
    print("Handoff revision 3 and anchor confirmed, no conversation text in downloaded ZIP.")


if __name__ == "__main__":
    main()
