"""Drive the real team UI with a single disposable, mock-only worker turn."""

import argparse
import io
import json
import secrets
import subprocess
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path
from threading import Timer

import httpx
from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES
from repomind.worker import work_once


def run_worker(cfg, sessions):
    calls = []

    def respond(request):
        calls.append(request.url.host)
        assert request.url.host == "fixture.invalid"
        assert len(calls) == 1, "Editing must stop before a second provider call"
        plan = {"paths": ["shop/pricing.py"], "plan": ["核对金额单位", "检查优惠上限"]}
        message = {"content": json.dumps(plan)}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, sessions, httpx.MockTransport(respond))
    assert calls == ["fixture.invalid"]


def browser(url, out, tokens, cfg, sessions):
    # The browser first observes that neither preview nor enqueue spends a call.
    # Synchronize over pipes rather than sleeps or a test-only control endpoint.
    with subprocess.Popen(
        ["node", "qa/quota.cjs", url, out],
        cwd=ROOT,
        text=True,
        encoding="utf8",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        timer = Timer(100, proc.kill)
        timer.start()
        try:
            print(json.dumps(tokens), file=proc.stdin, flush=True)
            assert proc.stdout.readline().strip() == "queued", "Browser stopped before enqueue"
            run_worker(cfg, sessions)
            print("processed", file=proc.stdin, flush=True)
            if proc.wait() != 0:
                raise RuntimeError("Browser quota assertions failed")
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/browser")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist first")
    out.mkdir(parents=True, exist_ok=True)
    tokens = {key: secrets.token_hex(24) for key in ("owner", "reviewer", "other")}
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in SAMPLE_FILES.items():
            z.writestr(name, text)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        cfg = Config(
            database=f"sqlite:///{Path(tmp).as_posix()}/quota.db",
            embedded=False,
            demo=False,
            keys={
                tokens["owner"]: Principal("Orbit", "Developer", "developer"),
                tokens["reviewer"]: Principal("Orbit", "Reviewer", "reviewer"),
                tokens["other"]: Principal("Nova", "Developer", "developer"),
            },
            daily_call_limit=5,
            workspace_call_limits={"Orbit": 1},
            provider="openai",
            model="fixture-quota",
            base_url="https://fixture.invalid/v1",
        )
        with TestClient(
            create_app(cfg), headers={"Authorization": "Bearer " + tokens["owner"]}
        ) as c:
            c.post(
                "/api/repos", files={"file": ("orbit-shop.zip", source.getvalue())}
            ).raise_for_status()
            with serve(cfg) as url:
                browser(url, out, tokens, cfg, c.app.state.sessions)
    print(
        "Chrome quota: 2 workspaces, shared reviewer budget, 1 mock call, diagnosis, 429s, cancellation and history passed."
    )


if __name__ == "__main__":
    main()
