"""Launch the real UI and check the browser's actual downloads in a fresh workspace."""

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from repomind.api import create_app  # noqa: E402
from repomind.config import Config  # noqa: E402


@contextmanager
def serve(cfg):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        # A disconnected Chrome tab can leave a transport draining indefinitely.
        # Let Uvicorn finish lifespan shutdown (including SQLite disposal) before
        # the caller removes its temporary workspace, even in that case.
        server = uvicorn.Server(
            uvicorn.Config(create_app(cfg), log_level="warning", timeout_graceful_shutdown=4)
        )
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.1)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            worker.join(timeout=15)
            if worker.is_alive():
                raise RuntimeError("Browser QA server did not finish shutdown")


def main():
    out = ROOT / ".local" / "browser"
    out.mkdir(parents=True, exist_ok=True)
    assert (ROOT / "web/dist/index.html").exists(), "Build web/ first"
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        cfg = Config(
            database=f"sqlite:///{tmp}/demo.db",
            verify_sample=os.getenv("REPOMIND_VERIFY_SAMPLE") == "1",
        )
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/workbench.cjs", url, out],
                check=True,
                cwd=ROOT,
                timeout=110,
            )
            with zipfile.ZipFile(out / "comparison.zip") as report:
                delta = json.loads(report.read("comparison.json"))
                assert delta["counts"] == dict(
                    added=1, deleted=1, modified=2, renamed=1, unchanged=6
                )
                assert delta["changes"][-1]["old_path"] == "tests/test_refunds.py"
                assert delta["head"]["name"] == "orbit-shop-v2"
                assert "tests/test_refund_policy.py" in delta["tests"]
                (out / "REPORT.html").write_bytes(report.read("REPORT.html"))
                subprocess.run(["node", "qa/report.cjs", out], cwd=ROOT, check=True, timeout=35)
            # Use the separate review response, not any value read from the ZIP.
            trusted = json.loads((out / "review-anchors.json").read_bytes())
            result = json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        "scripts/verify_handoff.py",
                        str(out / "release.zip"),
                        "--json",
                        "--expect-task",
                        trusted["task"],
                        "--expect-base",
                        trusted["base"],
                        "--expect-patch",
                        trusted["patch"],
                    ],
                    cwd=ROOT,
                    timeout=15,
                )
            )
            assert result["ok"] and result["version"] == 2 and result["changed_files"] == 2
            print("Offline check matched the three anchors from the approval response.")
            patch = (out / "change.patch").read_bytes()
            with zipfile.ZipFile(out / "release.zip") as bundle:
                assert bundle.read("change.patch") == patch
                assert "PR.md" in bundle.namelist()
                details = json.loads(bundle.read("verification.json"))["impact"]
                assert details["roots"] == ["shop/pricing.py", "tests/test_checkout.py"]
                assert details["affected"][0]["chain"] == ["shop/checkout.py", "shop/pricing.py"]
                assert "shop/checkout.py → shop/pricing.py" in bundle.read("PR.md").decode("utf8")
                with zipfile.ZipFile(io.BytesIO((out / "base.zip").read_bytes())) as source:
                    for name in source.namelist():
                        assert source.read(name) == bundle.read("source/" + name)
                    source.extractall(tmp)
            subprocess.run(
                ["git", "apply", "--check", str(out / "change.patch")], cwd=tmp, check=True
            )
            subprocess.run(["git", "apply", str(out / "change.patch")], cwd=tmp, check=True)
            assert "DISCOUNT_CENTS" in (Path(tmp) / "shop/pricing.py").read_text("utf8")
            print("Browser downloads match; git apply --check and git apply passed.")


if __name__ == "__main__":
    main()
