"""The real-browser harness must release a demo database before temporary cleanup."""

import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI

from scripts import browser_qa as qa


def test_abandoned_connection_still_runs_lifespan_shutdown(tmp_path, monkeypatch):
    database = tmp_path / "navigation.db"
    closed = []
    grace = []

    @asynccontextmanager
    async def lifespan(app):
        connection = sqlite3.connect(database)
        try:
            yield
        finally:
            connection.close()
            closed.append(True)

    class Abandoned:
        def shutdown(self):
            # Simulate a reset Chrome connection which never notifies the server.
            pass

    class Draining(qa.uvicorn.Server):
        async def shutdown(self, sockets=None):
            grace.append(self.config.timeout_graceful_shutdown)
            self.config.timeout_graceful_shutdown = 0.05
            self.server_state.connections.add(Abandoned())
            await super().shutdown(sockets=sockets)

    monkeypatch.setattr(qa.uvicorn, "Server", Draining)
    monkeypatch.setattr(qa, "create_app", lambda cfg: FastAPI(lifespan=lifespan))
    with qa.serve(None):
        assert database.exists() and not closed
    assert len(grace) == 1 and grace[0] is not None and 0 < grace[0] < 15
    assert closed == [True]
    database.unlink()


def test_server_thread_timeout_is_reported(monkeypatch):
    worker = Mock()
    worker.is_alive.return_value = True
    server = SimpleNamespace(started=True, should_exit=False)
    monkeypatch.setattr(qa, "create_app", lambda cfg: FastAPI())
    monkeypatch.setattr(qa.uvicorn, "Server", lambda config: server)
    server.run = Mock()
    monkeypatch.setattr(qa, "threading", SimpleNamespace(Thread=lambda **kwargs: worker))
    with pytest.raises(RuntimeError, match="did not finish shutdown"), qa.serve(None):
        assert not server.should_exit
    assert server.should_exit
    worker.join.assert_called_once()
