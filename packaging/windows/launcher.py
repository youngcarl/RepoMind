"""RepoMind's Windows control window. The web UI stays in the user's own browser."""

import argparse
import ctypes
import multiprocessing
import os
import queue
import sys
import threading
from pathlib import Path


def prepare_environment():
    # The installed edition is a personal workspace, never an inherited deployment.
    for key in list(os.environ):
        if key.upper().startswith(
            ("REPOMIND_", "LANGCHAIN_", "LANGSMITH_", "OPENAI_", "ANTHROPIC_", "OTEL_")
        ) or key.upper() in {"BROWSER", "WEB_CONCURRENCY", "FORWARDED_ALLOW_IPS"}:
            del os.environ[key]
    data = Path(os.environ["LOCALAPPDATA"]) / "RepoMind" / "data"
    data.mkdir(parents=True, exist_ok=True)
    os.chdir(data)
    os.environ["REPOMIND_DATABASE"] = "sqlite:///repomind.db"
    # The windowed PyInstaller bootloader leaves these unset; uvicorn checks isatty().
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sys.stderr


def start(port, events):
    try:
        from serve_local import bind_local, serve

        with bind_local(port) as listener:
            serve(
                listener,
                browser=False,
                factory="repomind.api:create_local_app",
                on_ready=lambda server: events.put(("ready", server)),
            )
    except (Exception, SystemExit) as exc:
        if isinstance(exc.__cause__, OSError) and isinstance(exc, SystemExit):
            events.put(("error", f"端口 {port} 不可用，请退出其他实例或用 --port 更换端口。"))
        else:
            events.put(("error", f"本地服务启动失败（{type(exc).__name__}），请重试。"))
        raise
    finally:
        events.put(("done", None))


def main():
    import tkinter as tk
    from tkinter import messagebox

    cli = argparse.ArgumentParser()
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--no-browser", action="store_true")
    opts = cli.parse_args()
    ctypes.windll.user32.SetProcessDPIAware()
    window = tk.Tk()
    window.title("RepoMind")
    window.configure(bg="#f6f7fb")
    window.resizable(False, False)
    if getattr(sys, "frozen", False):
        window.iconbitmap(str(Path(sys._MEIPASS) / "mark.ico"))
    if not 1024 <= opts.port <= 65535:
        messagebox.showerror("RepoMind", "请选择 1024 到 65535 之间的端口。", parent=window)
        window.destroy()
        return 1
    # The handle remains open for the process lifetime. Inno checks AppMutex before
    # replacing/removing binaries, so it never kills a user's running server.
    create_mutex = ctypes.WinDLL("kernel32", use_last_error=True).CreateMutexW
    create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    create_mutex.restype = ctypes.c_void_p
    mutex = create_mutex(None, False, r"Local\RepoMind.7A75F608.61D0")
    if not mutex or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        messagebox.showinfo("RepoMind", "请使用已打开的 RepoMind 控制窗口。", parent=window)
        window.destroy()
        return 1
    try:
        prepare_environment()
    except (KeyError, OSError):
        messagebox.showerror("RepoMind", "无法访问本机用户数据目录。", parent=window)
        window.destroy()
        return 1

    events = queue.SimpleQueue()
    url = f"http://127.0.0.1:{opts.port}/"
    server = None
    closing = failed = False

    def open_ui():
        try:
            os.startfile(url)
        except OSError:
            status.set("请复制下方地址，在浏览器中打开。")

    def close():
        nonlocal closing
        if failed:
            window.destroy()
            return
        closing = True
        launch.configure(state="disabled")
        stop.configure(state="disabled")
        status.set("正在关闭本地服务…")
        if server is not None:
            server.should_exit = True

    def check():
        nonlocal server, failed
        while not events.empty():
            kind, value = events.get()
            if kind == "ready":
                server = value
                if closing:
                    server.should_exit = True
                else:
                    status.set("本地服务已就绪。退出此窗口会停止服务。")
                    address.set(url)
                    launch.configure(state="normal")
                    if not opts.no_browser:
                        open_ui()
            elif kind == "error":
                failed = True
                status.set(value)
                stop.configure(text="关闭", state="normal")
                launch.configure(state="disabled")
            elif kind == "done":
                if closing:
                    window.destroy()
                elif not failed:
                    failed = True
                    status.set("本地服务已停止，请关闭窗口后重新启动。")
                    launch.configure(state="disabled")
                return
        window.after(100, check)

    panel = tk.Frame(window, bg="#f6f7fb", padx=28, pady=24)
    panel.pack()
    common = {"bg": "#f6f7fb", "anchor": "w"}
    tk.Label(panel, text="RepoMind", font=("Segoe UI", 20, "bold"), fg="#292a61", **common).pack(
        fill="x"
    )
    status = tk.StringVar(value="正在启动本地服务…")
    tk.Label(
        panel,
        textvariable=status,
        fg="#39435b",
        font=("Microsoft YaHei UI", 10),
        justify="left",
        wraplength="280p",
        **common,
    ).pack(fill="x", pady=(9, 8))
    address = tk.StringVar()
    tk.Entry(
        panel,
        textvariable=address,
        width=40,
        font=("Consolas", 11),
        state="readonly",
        readonlybackground="#f6f7fb",
        fg="#4548c8",
        relief="flat",
    ).pack(fill="x")
    actions = tk.Frame(panel, bg="#f6f7fb")
    actions.pack(fill="x", pady=(20, 0))
    button = {
        "font": ("Microsoft YaHei UI", 10),
        "relief": "flat",
        "padx": 14,
        "pady": 7,
        "cursor": "hand2",
    }
    launch = tk.Button(
        actions,
        text="在浏览器中打开",
        command=open_ui,
        bg="#4548cf",
        fg="white",
        state="disabled",
        **button,
    )
    launch.pack(side="left")
    stop = tk.Button(
        actions, text="退出 RepoMind", command=close, fg="#252845", bg="#e6e8f5", **button
    )
    stop.pack(side="right")
    window.protocol("WM_DELETE_WINDOW", close)
    threading.Thread(target=start, args=(opts.port, events)).start()
    window.after(100, check)
    window.mainloop()
    return int(failed)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
