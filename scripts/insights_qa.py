"""Exercise operations UI with disposable team data, fixture responses and a synthetic calendar."""

import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import Task
from sqlalchemy import select

sys.path.insert(0, str(ROOT))
from scripts.agentbench.cases import CASES  # noqa: E402
from scripts.agentbench.protocol import BASE_URL, MODEL, SCENARIOS  # noqa: E402
from scripts.agentbench.runner import _run, _upload  # noqa: E402


def _create_history(cfg, author, reviewer, tmp):
    """Real local workflows. Explicit date offsets are fixtures, not production telemetry."""
    with TestClient(create_app(cfg), headers=author) as c:
        for age, case in reversed(list(enumerate(CASES))):
            repo = _upload(c, case)
            for scenario in SCENARIOS:
                result = _run(c, cfg, reviewer, repo["id"], case, scenario, None, tmp)
                assert result["matched"], result
            if age == 0:
                parent = c.get("/api/tasks").json()[0]
                assert parent["status"] == "failed"
                child = (
                    c.post(
                        "/api/tasks/" + parent["id"] + "/retry",
                        headers={"Idempotency-Key": "qa-first-retry"},
                        json={"confirm_remote": True},
                    )
                    .raise_for_status()
                    .json()
                )
                path = "/api/tasks/" + child["id"]
                c.post(path + "/cancel").raise_for_status()
                c.post(
                    path + "/retry",
                    headers={"Idempotency-Key": "qa-last-retry"},
                    json={"confirm_remote": True},
                ).raise_for_status()
            # Bucket by a seeded creation date. Inter-event timings come from unmodified traces.
            with c.app.state.sessions.begin() as db:
                tasks = db.scalars(select(Task).where(Task.repo_id == repo["id"]))
                for task in tasks:
                    task.created_at = (
                        datetime.fromisoformat(task.created_at) - timedelta(days=age, minutes=30)
                    ).isoformat(timespec="microseconds")
        metrics = c.get("/api/insights").raise_for_status().json()
        assert metrics["total"] == 32 and metrics["retries"] == 2
        assert metrics["usage"] == dict(calls=55, reported_calls=0, input_tokens=0, output_tokens=0)
        assert metrics["statuses"]["failed"] == 15 and metrics["recovered"] == 5
        return metrics


def main():
    out = ROOT / ".local" / "browser"
    out.mkdir(parents=True, exist_ok=True)
    assert (ROOT / "web/dist/index.html").exists(), "Build web/ before browser QA"
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        a, b = secrets.token_hex(24), secrets.token_hex(24)
        cfg = Config(
            database=f"sqlite:///{tmp}/fixture.db",
            demo=False,
            embedded=False,
            provider="openai",
            model=MODEL,
            key="fixture-only",
            base_url=BASE_URL,
            keys={
                a: Principal("Test-only", "Author", "developer"),
                b: Principal("Test-only", "Reviewer", "reviewer"),
            },
        )
        auth = {"Authorization": "Bearer " + a}

        _create_history(cfg, auth, {"Authorization": "Bearer " + b}, Path(tmp))
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/insights.cjs", url, out],
                input=a.encode(),
                cwd=ROOT,
                check=True,
                timeout=85,
            )


if __name__ == "__main__":
    main()
