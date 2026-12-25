"""Smoke-test the built UI against an isolated loopback API. No provider or worker."""

import argparse
import io
import secrets
import subprocess
import tempfile
import zipfile
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/browser")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist first")
    out.mkdir(parents=True, exist_ok=True)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path, value in SAMPLE_FILES.items():
            bundle.writestr(path, value)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        token = secrets.token_hex(24)
        cfg = Config(
            database=f"sqlite:///{Path(tmp).as_posix()}/pins.db",
            embedded=False,
            demo=False,
            keys={token: Principal("Engineering", "Alex", "developer")},
            model="fixture-pins",
            provider="openai",
            base_url="https://example.invalid/v1",
        )
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + token}) as c:
            c.post(
                "/api/repos", files={"file": ("orbit-shop.zip", archive.getvalue())}
            ).raise_for_status()
        # Embedded execution is off; the queued job never leaves this disposable DB.
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/pins.cjs", url, out],
                input=token.encode(),
                cwd=ROOT,
                check=True,
                timeout=90,
            )


if __name__ == "__main__":
    main()
