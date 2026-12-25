"""Package a clean checkout plus fresh built UI. Explicitly excludes local runtime state."""

import argparse
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--versioned", action="store_true", help="Keep the previous default ZIP untouched"
    )
    opts = parser.parse_args()
    os.chdir(ROOT)
    if subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=normal"]
    ).strip():
        raise SystemExit("Commit the intended release files before packaging.")
    dist = ROOT / "web" / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit("Run npm ci and npm run build in web/ first.")
    subprocess.run([sys.executable, "-I", "-S", "scripts/check_delivery.py"], check=True)
    release = ROOT / "release"
    release.mkdir(exist_ok=True)
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    archive = subprocess.check_output(["git", "archive", "--format=zip", "HEAD"])
    if opts.versioned:
        sys.path.insert(0, str(ROOT / "api"))
        from repomind import __version__

        target = release / f"RepoMind-v{__version__}.zip"
        if target.exists():
            raise SystemExit("Versioned bundle already exists. Use a new release version.")
    else:
        target = release / "RepoMind.zip"
    tmp = target.with_suffix(".tmp")
    with (
        zipfile.ZipFile(io.BytesIO(archive)) as repo,
        zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as bundle,
    ):
        for path in sorted(repo.namelist()):
            if path.endswith("/"):
                continue
            parts = Path(path).parts
            assert not set(parts).intersection(
                {".git", ".local", ".env", ".venv", "node_modules", "release"}
            )
            assert not path.endswith((".db", ".log", ".pem", ".key", ".sqlite3"))
            content = repo.read(path)
            if path.endswith(".cmd"):
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            bundle.writestr("RepoMind/" + path, content)
        for item in sorted(dist.rglob("*")):
            if item.is_file() and item.suffix in {".js", ".css", ".html", ".svg", ".woff2", ".png"}:
                bundle.write(item, "RepoMind/" + item.relative_to(ROOT).as_posix())
        bundle.writestr("RepoMind/REVISION", rev + "\n")
    with zipfile.ZipFile(tmp) as check:
        assert check.testzip() is None
        assert "RepoMind/RepoMind.cmd" in check.namelist()
        assert "RepoMind/web/dist/index.html" in check.namelist()
        print(f"{len(check.namelist())} entries, {tmp.stat().st_size:,} bytes; {rev[:8]}")
    if opts.versioned:
        os.link(tmp, target)
        tmp.unlink()
    else:
        os.replace(tmp, target)
    print(target)


if __name__ == "__main__":
    main()
