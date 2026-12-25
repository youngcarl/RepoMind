"""Check locked distributions inside the project interpreter before every launch."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import venv
from pathlib import Path

# Only this exit code permits repair. A broken interpreter must not trigger pip.
_MISMATCH = 23
_PROBE = r"""
import json, re, sys, sysconfig
from importlib import metadata
from pathlib import Path

root = Path.cwd() / ".venv"
if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != root:
    sys.exit(2)
sites = {Path(sysconfig.get_path(k)).resolve() for k in ("purelib", "platlib")}
if not all(site.is_relative_to(root) for site in sites):
    sys.exit(2)
expected = json.load(sys.stdin)
seen = {}
for dist in metadata.distributions(path=[str(site) for site in sites]):
    name = re.sub(r"[-_.]+", "-", dist.name or "").lower()
    if name in expected:
        if name in seen:
            sys.exit(23)
        seen[name] = dist.version
sys.exit(0 if seen == expected else 23)
"""


def _pins(data: bytes) -> dict[str, str]:
    pins = {}
    for line in data.decode("ascii").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        match = re.fullmatch(
            r"([a-zA-Z0-9]+(?:[-_.]+[a-zA-Z0-9]+)*)==([0-9][a-zA-Z0-9._+!-]*)", line
        )
        if not match:
            raise ValueError
        name = re.sub(r"[-_.]+", "-", match[1]).lower()
        if name in pins:
            raise ValueError
        pins[name] = match[2]
    if not pins:
        raise ValueError
    return pins


def _mark(stamp: Path, digest: str) -> None:
    if (
        stamp.is_file()
        and stamp.stat().st_size < 128
        and stamp.read_bytes().strip() == digest.encode()
    ):
        return
    with tempfile.NamedTemporaryFile(dir=stamp.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_text(digest, encoding="ascii")
        tmp.replace(stamp)
    finally:
        tmp.unlink(missing_ok=True)


def _custom_index(root: Path) -> bool:
    """Don't silently bypass a deployment's private or offline package source."""
    if any(
        os.getenv(k)
        for k in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS", "PIP_PROXY")
    ):
        return True
    custom = os.getenv("PIP_CONFIG_FILE")
    if custom:
        return custom != os.devnull
    home = Path.home()
    if os.name == "nt":
        files = [Path(os.environ.get(k, home)) / "pip/pip.ini" for k in ("APPDATA", "PROGRAMDATA")]
        files.extend([home / "pip/pip.ini", root / "pip.ini"])
    else:
        files = [
            Path(p) / "pip/pip.conf" for p in os.getenv("XDG_CONFIG_DIRS", "/etc/xdg").split(":")
        ]
        files.extend(
            [
                Path("/etc/pip.conf"),
                Path(os.getenv("XDG_CONFIG_HOME", home / ".config")) / "pip/pip.conf",
                home / ".pip/pip.conf",
                home / "Library/Application Support/pip/pip.conf",
                Path("/Library/Application Support/pip/pip.conf"),
                root / "pip.conf",
            ]
        )
    return any(path.is_file() for path in files)


def ensure_environment(py: Path, deps: Path, stamp: Path, *, rebuild: bool) -> None:
    """Never use the stamp as evidence of an installed package."""
    try:
        root = Path.cwd() / ".venv"
        expected_py = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        # The interpreter itself is normally a symlink on Unix; keep its invocation path.
        if py.absolute() != expected_py or root.resolve() != root:
            raise ValueError
        data = deps.read_bytes()
        pins = _pins(data)
        if not py.is_file():
            venv.create(root, with_pip=True)
            rebuild = True
        config = (root / "pyvenv.cfg").read_text(encoding="utf-8")
        if not re.search(r"(?im)^include-system-site-packages\s*=\s*false\s*$", config):
            raise ValueError
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("PYTHON", "PIP_", "REPOMIND_"))
        }
        env["PIP_CONFIG_FILE"] = os.devnull

        def run(*args: str, payload: bytes = b"") -> int:
            return subprocess.run(
                [str(expected_py), "-I", "-B", *args],
                input=payload,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                check=False,
            ).returncode

        def probe() -> int:
            return run("-c", _PROBE, payload=json.dumps(pins).encode())

        result = probe()
        if result not in (0, _MISMATCH):
            raise RuntimeError("Project interpreter check failed. Recreate .venv.")
        if rebuild or result == _MISMATCH:
            flags = [
                "--" + k[4:].replace("_", "-").lower()
                for k in ("PIP_NO_INDEX", "PIP_NO_CACHE_DIR")
                if os.getenv(k, "").lower() not in ("", "false", "0", "no", "off")
            ]
            if "--no-index" not in flags and _custom_index(root):
                raise RuntimeError(
                    "Custom pip configuration detected. Install api/requirements.lock "
                    "manually in .venv and restart without --rebuild."
                )
            if run(
                "-m",
                "pip",
                "--isolated",
                "--require-virtualenv",
                "--disable-pip-version-check",
                "--no-input",
                "install",
                *flags,
                *(f"{k}=={v}" for k, v in pins.items()),
            ):
                raise RuntimeError("Project pip install failed. Check package availability.")
            if probe() != 0:
                raise RuntimeError("Installed distributions do not match the project lock.")
        if data != deps.read_bytes():
            raise RuntimeError("Dependency lock changed during setup.")
        _mark(stamp, hashlib.sha256(data).hexdigest())
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("Invalid project environment, lock or installation marker.") from None
