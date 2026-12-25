"""Single-process launcher. The socket that announces readiness belongs to this process."""

import argparse
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def bind_local(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen()
        return sock
    except OSError as exc:
        sock.close()
        raise SystemExit(
            f"Cannot listen on {HOST}:{port}. Close the other process or choose another --port."
        ) from exc


def announce(port, *, browser):
    url = f"http://{HOST}:{port}/"
    print(f"RepoMind: {url}  Ctrl+C to stop.", flush=True)
    if browser:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()


def serve(listener, *, browser, factory="repomind.api:create_app", on_ready=None):
    # Imported only by the prepared interpreter, never during bootstrap.
    import uvicorn

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit:
                if on_ready is not None:
                    on_ready(self)
                announce(listener.getsockname()[1], browser=browser)

    cfg = uvicorn.Config(
        factory,
        factory=True,
        host=HOST,
        port=listener.getsockname()[1],
        workers=1,
        lifespan="on",
        access_log=False,
        proxy_headers=False,
    )
    LocalServer(cfg).run(sockets=[listener])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument("--no-browser", action="store_true")
    opts = cli.parse_args()
    if not 1024 <= opts.port <= 65535:
        cli.error("invalid port")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "api"))
    os.environ.setdefault("REPOMIND_DATABASE", "sqlite:///.local/repomind.db")
    with bind_local(opts.port) as listener:
        serve(listener, browser=not opts.no_browser, factory="repomind.api:create_local_app")


if __name__ == "__main__":
    main()
