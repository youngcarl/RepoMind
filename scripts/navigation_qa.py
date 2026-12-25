"""Keyboard regression on the compiled local demo. No model or persistent workspace."""

import os
import subprocess
import tempfile
from pathlib import Path

from browser_qa import ROOT, serve
from repomind.config import Config
from transplant_qa import persisted


def main():
    if not (ROOT / "web/dist/index.html").is_file():
        raise SystemExit("Build web/dist before checking navigation.")
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local) as tmp:
        db = Path(tmp) / "navigation.db"
        cfg = Config(database="sqlite:///" + db.as_posix(), demo=True, embedded=False)
        with serve(cfg) as origin:
            before = persisted(db)
            subprocess.run(
                ["node", "qa/navigation.cjs", origin],
                cwd=ROOT,
                check=True,
                timeout=75,
                env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before, "Keyboard navigation modified stored data."
    print("Navigation completed without database changes.")


if __name__ == "__main__":
    main()
