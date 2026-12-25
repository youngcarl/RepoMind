"""End-to-end recovery in an isolated team workspace. No live keys or provider."""

import io
import secrets
import subprocess
import tempfile
import zipfile

import httpx
from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT
from repomind.worker import work_once


def prepare(cfg, token):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path, value in SAMPLE_FILES.items():
            z.writestr(path, value)
    auth = {"Authorization": "Bearer " + token}
    with TestClient(create_app(cfg), headers=auth) as c:
        repo = c.post("/api/repos", files={"file": ("orbit-shop.zip", archive.getvalue())})
        repo.raise_for_status()
        request = {"repo_id": repo.json()["id"], "prompt": SAMPLE_PROMPT}
        preview = c.post("/api/context/preview", json=request).raise_for_status().json()
        task = c.post(
            "/api/tasks",
            headers={"Idempotency-Key": "ui-lifecycle"},
            json=dict(
                **request, mode="remote", context_digest=preview["digest"], confirm_remote=True
            ),
        )
        task.raise_for_status()
        mock = httpx.MockTransport(lambda _: httpx.Response(429))
        assert work_once(cfg, c.app.state.sessions, mock)
        failure = c.get("/api/tasks").json()[0]
        assert failure["diagnosis"]["code"] == "provider_rate_limit"


def main():
    out = ROOT / ".local" / "browser"
    out.mkdir(parents=True, exist_ok=True)
    assert (ROOT / "web/dist/index.html").exists(), "Build the UI first"
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        token = secrets.token_hex(24)
        cfg = Config(
            database=f"sqlite:///{tmp}/test.db",
            embedded=False,
            demo=False,
            keys={token: Principal("Engineering", "Alex", "developer")},
            model="fixture-429",
            provider="openai",
            base_url="https://example.invalid/v1",
        )
        prepare(cfg, token)
        # No worker during the UI test: the successor stays queued until cancelled.
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/lifecycle.cjs", url, out],
                input=token.encode(),
                cwd=ROOT,
                check=True,
                timeout=65,
            )


if __name__ == "__main__":
    main()
