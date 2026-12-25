"""Integration against a disposable empty PostgreSQL instance. No truncation or schema drops."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config
from repomind.sample import SAMPLE_PROMPT
from repomind.store import take_job
from repomind.worker import work_once


@pytest.mark.skipif(
    not os.getenv("REPOMIND_TEST_PG"), reason="set REPOMIND_TEST_PG to disposable PostgreSQL"
)
def test_postgres_worker_pool_and_review_race():
    cfg = Config(database=os.environ["REPOMIND_TEST_PG"], embedded=False)
    assert cfg.database.startswith("postgresql+psycopg://")
    with TestClient(create_app(cfg)) as c, ThreadPoolExecutor(6) as pool:
        repo = c.get("/api/repos").json()[0]

        def submit(key):
            response = c.post(
                "/api/tasks",
                json=dict(repo_id=repo["id"], mode="demo", prompt=SAMPLE_PROMPT),
                headers={"Idempotency-Key": key},
            )
            assert response.status_code == 202
            return response.json()["id"]

        keys = [uuid4().hex for _ in range(8)]
        ids = list(pool.map(submit, keys + keys))
        assert len(set(ids)) == 8
        sessions = c.app.state.sessions
        assert sum(pool.map(lambda _: work_once(cfg, sessions), range(12))) == 8
        assert take_job(sessions) is None
        for tid in set(ids):
            events = c.get(f"/api/tasks/{tid}/events").json()
            assert sum(row["kind"] == "started" for row in events) == 1
            assert events[-1]["kind"] == "ready"

        def review(i):
            return c.post(
                f"/api/tasks/{ids[0]}/review",
                json={"decision": "approve" if i % 2 else "reject", "comment": "review"},
                headers={"X-Demo-Role": "reviewer"},
            ).status_code

        assert sorted(pool.map(review, range(6))) == [200, 409, 409, 409, 409, 409]
