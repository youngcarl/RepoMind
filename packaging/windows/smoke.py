"""Install into a fresh test directory, use the offline UI/API, and uninstall again."""

import argparse
import ctypes
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import winreg
from ctypes import wintypes
from pathlib import Path

UNINSTALL = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{7A75F608-61D0-4E63-A607-B181FE7C3A06}_is1"
)
SILENT = ["/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART"]
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def installed():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL) as key:
            return Path(winreg.QueryValueEx(key, "InstallLocation")[0])
    except FileNotFoundError:
        return None


def close_window(process):
    # Only close the Tk control window belonging to this exact test process.
    user = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    @callback
    def close(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid:
            text = ctypes.create_unicode_buffer(100)
            user.GetWindowTextW(hwnd, text, len(text))
            if text.value == "RepoMind":
                user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user.EnumWindows(close, 0)
    try:
        return process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise


def get(url):
    with LOCAL.open(url, timeout=3) as response:
        return response.read()


def run_app(exe, home, browser):
    with socket.socket() as temporary:
        temporary.bind(("127.0.0.1", 0))
        port = temporary.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = dict(
        os.environ,
        LOCALAPPDATA=str(home),
        REPOMIND_DATABASE="not-a-database",
        REPOMIND_DEMO="0",
        REPOMIND_PROVIDER="invalid",
        REPOMIND_EMBEDDED="0",
        PATH=os.path.join(os.environ["SystemRoot"], "System32"),
    )
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    app = subprocess.Popen(
        [exe, "--port", str(port), "--no-browser"], cwd=exe.parent, env=env, startupinfo=startup
    )
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and app.poll() is None:
            try:
                health = json.loads(get(base + "/api/health"))
            except (OSError, urllib.error.URLError):
                time.sleep(0.25)
            else:
                assert health["status"] == "ok"
                break
        else:
            raise RuntimeError(f"No healthy local server; exit code: {app.poll()}")
        page = get(base + "/").decode()
        scripts = re.findall(r'src="(/assets/[^"]+\.js)"', page)
        assert "RepoMind" in page and scripts
        assert any(b"/local-model" in get(base + path) for path in scripts)
        session = json.loads(get(base + "/api/session"))
        assert session["demo"] and not session["remote_enabled"]
        assert session["local_models"]
        settings = json.loads(get(base + "/api/local-model"))
        assert not settings["enabled"] and settings["providers"]
        foreign = urllib.request.Request(
            base + "/api/local-model", headers={"Origin": "https://example.invalid"}
        )
        try:
            LOCAL.open(foreign, timeout=3)
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError("Cross-origin access should not be allowed.")
        if browser:
            subprocess.run(
                ["node", Path(__file__).with_name("ui.cjs"), base], timeout=55, check=True
            )
            assert not json.loads(get(base + "/api/local-model"))["enabled"]
        assert json.loads(get(base + "/api/repos"))
        tasks = json.loads(get(base + "/api/tasks"))
        assert tasks and tasks[0]["mode"] == "demo" and tasks[0]["status"] == "pending_review"
        print(f"Offline UI, local settings, demo task: {tasks[0]['status']}", flush=True)
    finally:
        result = close_window(app)
    assert result == 0, f"Unclean shutdown ({result})"
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    database = home / "RepoMind/data/repomind.db"
    assert database.stat().st_size > 0 and not (exe.parent / "repomind.db").exists()
    return database


def test(setup, root, browser):
    if installed() is not None:
        raise RuntimeError("A RepoMind installation already exists; use a clean test account.")
    programs = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 2, None, 0, programs) != 0:
        raise RuntimeError("Cannot resolve the current user's Start Menu.")
    folder = Path(programs.value)
    group = folder / "RepoMind"
    if group.exists():
        raise RuntimeError("Existing shortcut folder; use a clean test account.")
    shortcut = group / "RepoMind.lnk"
    dest = root / "测试 安装"
    exe = dest / "RepoMind.exe"
    try:
        subprocess.run([setup, *SILENT, f"/DIR={dest}"], timeout=120, check=True)
        assert installed() == dest and exe.is_file()
        assert shortcut.is_file()
        print("Per-user install and Start Menu shortcut: OK", flush=True)
        database = run_app(exe, root / "测试 用户", browser)
        print("Window close, server shutdown and SQLite data: OK", flush=True)
    finally:
        uninstaller = dest / "unins000.exe"
        if installed() == dest and uninstaller.is_file():
            subprocess.run([uninstaller, *SILENT], timeout=120, check=True)
    assert not exe.exists() and not shortcut.exists() and installed() is None
    assert database.stat().st_size > 0
    print("Uninstall, shortcut removal and data retention: OK", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("setup", type=Path)
    cli.add_argument("--work", type=Path)
    cli.add_argument("--browser", action="store_true")
    args = cli.parse_args()
    if not __debug__:
        cli.error("Run smoke.py without -O.")
    with tempfile.TemporaryDirectory(dir=args.work, prefix="rm-qa-") as work:
        test(args.setup.resolve(), Path(work).resolve(), args.browser)
