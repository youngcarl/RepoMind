"""The only process permitted to use an inference credential or a verifier."""

import logging
import os
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from .config import Config
from .flow import execute
from .store import LeaseLost, QuotaBlocked, open_store, record, take_job

log = logging.getLogger(__name__)


def work_once(config, sessions, transport=None, *, candidate_check=None, current_config=None):
    job = take_job(sessions)
    if not job:
        return False
    task, repo, lease = job
    if current_config is not None:
        config = current_config()

    def emit(*args, **kwargs):
        record(
            sessions, task.id, lease, *args, call_limit=config.call_limit(task.workspace), **kwargs
        )

    try:
        try:
            execute(config, task, repo, emit, transport, candidate_check=candidate_check)
        except QuotaBlocked:
            return True
        except LeaseLost:
            raise
        except Exception as exc:
            # Tracebacks of model and SQL failures can contain code/credentials.
            log.error("task=%s failure=%s", task.id, type(exc).__name__)
            emit("failed", "内部错误，任务已停止", status="failed", error="任务异常中止")
    except LeaseLost:
        log.warning("Stale worker discarded task=%s", task.id)
    return True


def loop(config, sessions, stop, *, current_config=None):
    while not stop.is_set():
        try:
            if not work_once(config, sessions, current_config=current_config):
                stop.wait(0.45)
        except SQLAlchemyError as exc:
            log.warning("Database unavailable: %s", type(exc).__name__)
            stop.wait(2)


if __name__ == "__main__":
    cfg = Config.load(worker=True)
    if cfg.database.startswith("sqlite") and os.getenv("REPOMIND_ALLOW_SQLITE_WORKER") != "1":
        raise SystemExit("Use embedded worker with SQLite; deploy standalone workers on PostgreSQL")
    eng, sessions = open_store(cfg.database)
    try:
        loop(cfg, sessions, Event())
    finally:
        eng.dispose()
