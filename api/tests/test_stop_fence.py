"""A refused message may only be attributed to the worker that wins the final write."""

import time
from dataclasses import replace

import pytest
from repomind import budget_stop as b
from repomind import store
from sqlalchemy import event


@pytest.fixture
def jobs(tmp_path):
    engine, sessions = store.open_store("sqlite:///" + (tmp_path / "fence.db").as_posix())
    store.Base.metadata.create_all(engine)
    try:
        with sessions.begin() as db:
            repo = store.Repo(
                id="example",
                workspace="demo",
                name="fixture",
                files={},
                graph={},
                revision="a" * 64,
            )
            db.add(repo)
            db.flush()
            task = store.Task(
                id="job",
                repo_id=repo.id,
                workspace=repo.workspace,
                requested_by="author",
                prompt="test",
                mode="remote",
                status="running",
                lease="live",
                lease_until=time.time() + 60,
                idem="fence-example",
                usage={"calls": 1},
            )
            db.add(task)
        yield sessions
    finally:
        engine.dispose()


def finish(sessions, lease="live", stop=b.Stop("edit", 48001, 48000, 47200, 0)):
    store.record(
        sessions,
        "job",
        lease,
        "failed",
        b.MESSAGE,
        status="failed",
        error=b.MESSAGE,
        budget_stop=stop,
    )


def pristine(sessions):
    with sessions() as db:
        row = db.get(store.Task, "job")
        assert row.status == "running" and row.lease == "live" and row.error is None
        assert not any(
            db.query(model).count() for model in (store.TaskFailure, store.Trace, store.BudgetStop)
        )


def test_lease_and_single_terminal_event(jobs):
    with pytest.raises(store.LeaseLost):
        finish(jobs, "old")
    pristine(jobs)
    finish(jobs)
    with pytest.raises(store.LeaseLost):
        finish(jobs)
    with jobs() as db:
        assert db.get(store.TaskFailure, "job").code == "context_budget"
        assert db.get(store.BudgetStop, "job").characters == 48001
        assert db.query(store.Trace).one().kind == "failed"


@pytest.mark.parametrize(
    "change",
    [
        dict(stage="repair", repair_extra=1000),
        dict(characters=48000),
        dict(source_json=48001),
        dict(repair_extra=1),
        dict(characters=True),
    ],
)
def test_inconsistent_measurement_rolls_back(jobs, change):
    with pytest.raises(ValueError):
        finish(jobs, stop=replace(b.Stop("edit", 48001, 48000, 47200, 0), **change))
    pristine(jobs)


def test_detail_insert_failure_is_atomic(jobs):
    def abort(*args):
        raise RuntimeError("interrupted")

    event.listen(store.BudgetStop, "before_insert", abort)
    try:
        with pytest.raises(RuntimeError, match="interrupted"):
            finish(jobs)
    finally:
        event.remove(store.BudgetStop, "before_insert", abort)
    pristine(jobs)
