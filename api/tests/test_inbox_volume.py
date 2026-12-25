"""Compare every page to a deterministic, in-memory oracle, not to the API itself.

This fixture tests the read model only. No real source, live inference, or worker.
"""

from collections import Counter
from random import Random

from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import Repo, ReviewEvent, Task
from sqlalchemy import event, insert

SECRET = "never-project-this"
ROWS = 4800


def _seed(sessions):
    rng = Random(117)
    repos, jobs, events = [], [], []
    expected = {"author": [], "reviewer": []}
    for i in range(120):
        repos.append(
            dict(
                id=f"{i:032x}",
                name=f"Repo {i}",
                workspace="W",
                revision="0" * 64,
                files={"private.py": SECRET},
                graph={"files": [], "symbols": [], "edges": []},
            )
        )
    for i in range(ROWS):
        task_id = f"{i:032x}"
        repo_id = repos[i % 120]["id"]
        # Many ties, with all actionable rows outside a latest-100 catalog.
        stamp = f"2026-01-{1 + i // 200:02}T00:00:00.000000+00:00"
        status = "pending_review" if i < 960 else "approved"
        jobs.append(
            dict(
                id=task_id,
                repo_id=repo_id,
                workspace="W",
                requested_by="Alice",
                created_at=stamp,
                updated_at=stamp,
                mode="demo",
                status=status,
                prompt=SECRET,
                diff=SECRET,
                idem=task_id,
            )
        )
        states = [
            rng.randint(1, 3) if status == "pending_review" else 3 for _ in range(rng.randint(0, 4))
        ]
        waiting, ready = [], []
        revision = 0
        for j, state in enumerate(states):
            thread = f"{4 * i + 3 - j:032x}"
            if state == 1:
                waiting.append(thread)
            if state == 2:
                ready.append(thread)
            for action in ("open", "reply", "resolve")[:state]:
                revision += 1
                events.append(
                    dict(
                        task_id=task_id,
                        thread_id=thread,
                        revision=revision,
                        action=action,
                        actor="Alice" if action == "reply" else "Ben",
                        patch_sha256="0" * 64,
                        at=stamp,
                        body=SECRET,
                    )
                )
        if status == "pending_review":

            def want(name, kind, first):
                expected[name].append((task_id, repo_id, kind, first, len(waiting), len(ready)))

            if waiting:
                want("author", "reply", waiting[0])
            if ready:
                want("reviewer", "resolve", ready[0])
            elif not waiting:
                want("reviewer", "review", None)
    rng.shuffle(jobs)
    rng.shuffle(events)
    with sessions.begin() as db:
        db.execute(insert(Repo), repos)
        db.execute(insert(Task), jobs)
        db.execute(insert(ReviewEvent), events)
    return expected


def _walk(c, who, wanted, statements):
    counts = Counter(r[2] for r in wanted)
    cursor = None
    found = []
    while True:
        params = {"limit": 43}
        if cursor:
            params["cursor"] = cursor
        statements.clear()
        r = c.get("/api/inbox", headers={"Authorization": "Bearer " + who}, params=params)
        assert r.status_code == 200 and SECRET not in r.text
        assert len(statements) == 1
        assert all(
            field not in statements[0]
            for field in (
                "tasks.prompt",
                "tasks.diff",
                "tasks.review",
                "task_review_events.body",
                "repositories.files",
                "repositories.graph",
            )
        )
        page = r.json()
        assert page["counts"] == {k: counts[k] for k in ("reply", "review", "resolve", "revise")}
        for row in page["items"]:
            found.append(
                tuple(
                    row[key]
                    for key in (
                        "task_id",
                        "repo_id",
                        "kind",
                        "thread_id",
                        "reply_count",
                        "resolve_count",
                    )
                )
            )
        cursor = page["next_cursor"]
        if not cursor:
            break
        assert len(page["items"]) == 43 and len(found) < len(wanted)
    assert found == wanted


def test_whole_inbox_beyond_both_catalog_limits(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/inbox_volume.db",
        demo=False,
        embedded=False,
        keys={
            "author": Principal("W", "Alice", "developer"),
            "reviewer": Principal("W", "Ben", "reviewer"),
        },
    )
    with TestClient(create_app(cfg)) as c:
        sessions = c.app.state.sessions
        expected = _seed(sessions)
        headers = {"Authorization": "Bearer reviewer"}
        visible = c.get("/api/repos", headers=headers).raise_for_status().json()
        assert len(visible) == 100
        assert {r[1] for r in expected["reviewer"]} - {r["id"] for r in visible}
        assert {
            r["status"] for r in c.get("/api/tasks", headers=headers).raise_for_status().json()
        } == {"approved"}
        statements = []
        with sessions() as db:
            engine = db.get_bind()

        @event.listens_for(engine, "before_cursor_execute")
        def capture(conn, cursor, stmt, params, context, many):
            statements.append(stmt)

        for who, wanted in expected.items():
            _walk(c, who, wanted, statements)
