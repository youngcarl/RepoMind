"""Launch the packaged app under a project-only venv; no global installs."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--no-browser", action="store_true")
    cli.add_argument("--rebuild", action="store_true")
    opts = cli.parse_args()
    if not 1024 <= opts.port <= 65535:
        cli.error("invalid port")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "scripts"))
    from launch_env import ensure_environment
    from serve_local import bind_local

    # Fail fast before installing anything. The child binds independently before
    # starting the application; a late port conflict cannot trigger the browser.
    with bind_local(opts.port):
        pass
    Path(".local").mkdir(exist_ok=True)
    py = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    try:
        ensure_environment(
            py, ROOT / "api/requirements.lock", ROOT / ".local/python-ready", rebuild=opts.rebuild
        )
        if opts.rebuild or not Path("web/dist/index.html").is_file():
            npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            if not npm:
                raise SystemExit("Build from source requires Node 22.13+ and npm.")
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd="web", check=True)
            subprocess.run([npm, "run", "build"], cwd="web", check=True)
        args = [
            py,
            "-I",
            "-B",
            "-X",
            "utf8",
            ROOT / "scripts/serve_local.py",
            "--port",
            str(opts.port),
        ]
        if opts.no_browser:
            args.append("--no-browser")
        return subprocess.call(args)
    except RuntimeError as exc:
        raise SystemExit(f"Setup failed: {exc}") from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"Setup failed (exit {exc.returncode}). Check dependencies and retry."
        ) from exc
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
