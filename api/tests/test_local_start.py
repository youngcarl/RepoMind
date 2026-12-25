"""Startup never advertises a URL owned by another process or a failing app."""

import asyncio
import socket
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI

from scripts import serve_local as local


@pytest.mark.parametrize("script", ["start", "serve_local"])
def test_occupied_port_is_not_probed(script):
    with local.bind_local(0) as peer:
        port = peer.getsockname()[1]
        target = Path(__file__).resolve().parents[2] / "scripts" / f"{script}.py"
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(target), "--port", str(port), "--no-browser"],
            capture_output=True,
            timeout=18,
        )
        assert result.returncode and b"Cannot listen" in result.stderr
        assert b"RepoMind: http" not in result.stdout
        peer.settimeout(0.09)
        with pytest.raises(socket.timeout):
            peer.accept()


@pytest.mark.parametrize("browser", [True, False])
def test_ready_only_after_lifespan_and_bound_loopback(monkeypatch, browser, capsys):
    steps = []
    address = []
    opened = threading.Event()

    @asynccontextmanager
    async def warming(app):
        assert not opened.is_set()
        steps.append("initialized")
        yield
        steps.append("closed")

    def factory():
        app = FastAPI(lifespan=warming)

        @app.get("/")
        async def index():
            return {"ready": True}

        return app

    def remember(url):
        address.append(url)
        opened.set()

    async def check(self):
        assert self.started and self.servers[0].is_serving()
        assert steps == ["initialized"]
        async with asyncio.timeout(4):
            reader, writer = await asyncio.open_connection(local.HOST, port)
            writer.write(b"GET / HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            await writer.drain()
            assert b'"ready":true' in await reader.read()
            writer.close()
            await writer.wait_closed()
            steps.append("served")

    monkeypatch.setattr(local.webbrowser, "open", remember)
    monkeypatch.setattr(uvicorn.Server, "main_loop", check)
    with local.bind_local(0) as listener:
        port = listener.getsockname()[1]
        local.serve(listener, browser=browser, factory=factory)
    url = f"http://127.0.0.1:{port}/"
    assert capsys.readouterr().out.count(url) == 1
    assert steps == ["initialized", "served", "closed"]
    assert opened.wait(0.25) is browser
    assert address == ([url] if browser else [])


def test_failed_lifespan_never_announces(monkeypatch, capsys):
    @asynccontextmanager
    async def broken(app):
        raise RuntimeError("synthetic startup failure")
        yield

    announced = []
    monkeypatch.setattr(local, "announce", lambda *a, **kw: announced.append(kw))
    with local.bind_local(0) as listener, pytest.raises(SystemExit) as stopped:
        local.serve(listener, browser=True, factory=lambda: FastAPI(lifespan=broken))
    assert stopped.value.code != 0 and not announced
    assert "RepoMind: http" not in capsys.readouterr().out
