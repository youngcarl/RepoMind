"""Exercise real isolated metadata reads; the installer never runs in these tests."""

import hashlib
import os
import subprocess
import venv
from pathlib import Path

import pytest

from scripts.launch_env import _pins, ensure_environment

LOCK = Path(__file__).resolve().parents[2] / "api" / "requirements.lock"


def test_lock_supports_all_current_pins():
    pins = _pins(LOCK.read_bytes())
    assert len(pins) == 57
    assert {"pygments", "pydantic-core", "uvicorn"} <= pins.keys()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(root)
    py = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = next(root.rglob("site-packages"))
    lock = tmp_path / "requirements.lock"
    lock.write_bytes(b"My_Demo==1.0\nexample==2.0\n")
    stamp = tmp_path / "marker"
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PIP_TARGET", str(tmp_path))
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("REPOMIND_FAKE_SECRET", "sensitive")
    actual = subprocess.run
    history = []

    def metadata(name, version, folder=site):
        directory = folder / f"{name}-1.0.dist-info"
        directory.mkdir(exist_ok=True)
        (directory / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n", encoding="ascii")

    def healthy():
        metadata("my-demo", "1.0")
        metadata("Example", "2.0")

    def recreate():
        py.unlink()

        def create(path, *, with_pip):
            assert path == root and with_pip
            py.touch()
            history.append("create")

        monkeypatch.setattr(venv, "create", create)

    def start(*, rebuild=False, install=None):
        def offline(args, **options):
            assert args[:3] == [str(py), "-I", "-B"]
            assert not {"PIP_TARGET", "PYTHONPATH", "REPOMIND_FAKE_SECRET"} & options["env"].keys()
            assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
            if "create" in history and args[3] == "-c":
                history.append("check")
                return subprocess.CompletedProcess(args, 0)
            if args[3] == "-c":
                history.append("check")
                return actual(args, **options)
            assert args[3:5] == ["-m", "pip"]
            history.append("pip")
            assert {
                "install",
                "--isolated",
                "--require-virtualenv",
                "--no-index",
                "my-demo==1.0",
                "example==2.0",
            } <= set(args)
            assert install is not None, "unexpected installer invocation"
            return subprocess.CompletedProcess(args, install() or 0)

        monkeypatch.setattr(subprocess, "run", offline)
        ensure_environment(py, lock, stamp, rebuild=rebuild)

    start.recreate = recreate
    return start, healthy, metadata, history, stamp, digest


def test_missing_venv_forces_install_despite_old_marker(project):
    start, healthy, _, history, stamp, digest = project
    stamp.write_text(digest)
    start.recreate()
    start(install=healthy)
    assert history == ["create", "check", "pip", "check"]


def test_private_registry_not_replaced_with_public_index(project, monkeypatch):
    start, _, _, history, stamp, _ = project
    monkeypatch.delenv("PIP_NO_INDEX")
    monkeypatch.setenv("PIP_INDEX_URL", "https://sensitive.invalid/")
    with pytest.raises(RuntimeError, match="manually") as exc:
        start()
    assert "sensitive" not in str(exc.value)
    assert history == ["check"]
    assert not stamp.exists()


def test_healthy_environment_heals_stamp_without_installing(project):
    start, healthy, _, history, stamp, digest = project
    healthy()
    start()
    assert stamp.read_text() == digest
    stamp.write_bytes(b"\xff\xfe\x00")
    start()
    assert stamp.read_text() == digest
    os.utime(stamp, (1700000000, 1700000000))
    original = stamp.stat().st_mtime_ns
    start()
    assert stamp.stat().st_mtime_ns == original
    assert history == ["check"] * 3


@pytest.mark.parametrize("state", ["missing", "version", "rebuild"])
def test_old_marker_never_skips_repair(project, state):
    start, healthy, metadata, history, stamp, digest = project
    stamp.write_text(digest)
    if state == "missing":
        metadata("example", "2.0")
        metadata("My_Demo", "1.0", Path.cwd())  # PYTHONPATH must not count.
    else:
        healthy()
        if state == "version":
            metadata("my-demo", "0.1")

    start(rebuild=state == "rebuild", install=healthy)
    assert history == ["check", "pip", "check"]
    assert stamp.read_text() == digest


@pytest.mark.parametrize("exit_code", [0, 1])
def test_failed_install_or_bad_postcheck_never_marks_ready(project, exit_code):
    start, _, _, history, stamp, _ = project
    with pytest.raises(RuntimeError):
        start(install=lambda: exit_code)
    assert not stamp.exists()
    assert history == (["check", "pip"] if exit_code else ["check", "pip", "check"])


@pytest.mark.parametrize("invalid", ["prefix", "system", "lock", "duplicate"])
def test_refuse_external_install_and_untrusted_lock(project, invalid):
    start, _, _, history, stamp, _ = project
    if invalid == "prefix":
        with pytest.raises(RuntimeError):
            ensure_environment(Path("python"), Path("requirements.lock"), stamp, rebuild=True)
    else:
        if invalid == "system":
            Path(".venv/pyvenv.cfg").write_text("include-system-site-packages = true")
        else:
            lock = (
                "private_name==1\nPrivate-Name==2\n"
                if invalid == "duplicate"
                else "--index-url sensitive\n"
            )
            Path("requirements.lock").write_text(lock)
        with pytest.raises(RuntimeError) as exc:
            start()
        assert "sensitive" not in str(exc.value)
    assert not history
    assert not stamp.exists()
