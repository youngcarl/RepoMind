"""Independent team API with an approved synthetic task. No worker during browser use."""

import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal

sys.path.insert(0, str(ROOT))
from scripts.agentbench.cases import CASES  # noqa: E402
from scripts.agentbench.protocol import BASE_URL, MODEL  # noqa: E402
from scripts.agentbench.runner import _run, _upload  # noqa: E402


def main():
    out = ROOT / ".local/browser"
    out.mkdir(parents=True, exist_ok=True)
    assert (ROOT / "web/dist/index.html").exists(), "Build web/ before browser QA"
    author, reviewer = secrets.token_hex(24), secrets.token_hex(24)
    credentials = {"Authorization": "Bearer " + author}
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        cfg = Config(
            database=f"sqlite:///{tmp}/snapshots.db",
            embedded=False,
            demo=False,
            provider="openai",
            model=MODEL,
            key="fixture-only",
            base_url=BASE_URL,
            keys={
                author: Principal("Demo Team", "Author", "developer"),
                reviewer: Principal("Demo Team", "Reviewer", "reviewer"),
            },
        )
        with TestClient(create_app(cfg), headers=credentials) as client:
            case = CASES[0]
            base = _upload(client, case)
            result = _run(
                client,
                cfg,
                {"Authorization": "Bearer " + reviewer},
                base["id"],
                case,
                "direct",
                None,
                Path(tmp),
            )
            assert result["matched"], result
            task = client.get("/api/tasks").raise_for_status().json()[0]
            assert task["status"] == "approved"
            before = client.get("/api/repos/" + base["id"] + "/archive").raise_for_status()
            assert before.content
        with serve(cfg) as url:
            payload = dict(token=author, task=task["id"], base=base["id"], target=case.target)
            subprocess.run(
                ["node", "qa/snapshots.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(payload).encode(),
                timeout=100,
            )
        with TestClient(create_app(cfg), headers=credentials) as client:
            assert client.get("/api/tasks").json() == [task]
            assert len(client.get("/api/repos").json()) == 2
            link = client.get("/api/tasks/" + task["id"] + "/snapshot").json()["derivation"]
            assert link["changed_paths"] == [case.target]
            assert link["base_revision"] == base["revision"] != link["head_revision"]
            assert client.get("/api/repos/" + base["id"]).json() == base
        print("Cold start preserved both snapshots and original task; no follow-up submitted.")


if __name__ == "__main__":
    main()
