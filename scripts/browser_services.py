"""Local browser entrypoints for the official NautilusTrader notebook/report.

No trading processes are started here. Tokens stay in runtime state/log files,
never in console output. Stop uses authenticated HTTP shutdown, not taskkill.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
from ctypes import wintypes
import datetime as dt
import hmac
import http.server
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
STATE = RUNTIME / "browser-services.json"
NOTEBOOKS = ROOT / "notebooks"
REPORTS = ROOT / "reports"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PORTS = {"jupyter": 8888, "reports": 8788}
LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def identity(pid: int) -> dict | None:
    """PID + kernel creation time + executable prevents PID-reuse mistakes."""
    if os.name != "nt":
        raise RuntimeError("此启动器仅支持 Windows。")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value != 259:
            return None
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            return None
        return {"created": (created.dwHighDateTime << 32) | created.dwLowDateTime,
                "executable": os.path.normcase(os.path.abspath(image.value))}
    finally:
        kernel.CloseHandle(handle)


def owned(record: dict) -> bool:
    pid = record.get("pid")
    return isinstance(pid, int) and identity(pid) == record.get("identity") and bool(record.get("identity"))


def load_state() -> dict:
    if not STATE.exists():
        return {"schema": 1, "root": str(ROOT), "services": {}}
    try:
        value = json.loads(STATE.read_text(encoding="utf-8"))
        if value.get("schema") != 1 or value.get("root") != str(ROOT) or not isinstance(value.get("services"), dict):
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise RuntimeError("本机服务状态文件异常；已保留原文件，拒绝接管或停止未知进程。") from None


def save_state(value: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    temporary = STATE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, STATE)


@contextlib.contextmanager
def command_lock():
    import msvcrt
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / "browser-services.lock").open("a+b") as stream:
        stream.seek(0)
        if not stream.read(1):
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("另一个启动或停止操作正在进行，请稍后重试。") from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def request(name: str, record: dict, path: str, method="GET"):
    # Deliberately no token in URL, traceback, or exception output.
    prefix = "token" if name == "jupyter" else "Bearer"
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORTS[name]}{path}",
        data=b"" if method == "POST" else None,
        headers={"Authorization": f"{prefix} {record['token']}"}, method=method,
    )
    with LOCAL_HTTP.open(req, timeout=2) as response:
        return response.status, response.read(16384)


def ready(name: str, record: dict) -> bool:
    if not owned(record):
        return False
    try:
        status, body = request(name, record, "/api/status" if name == "jupyter" else "/__health")
        return status == 200 and (name == "jupyter" or json.loads(body).get("instance") == record.get("instance"))
    except (OSError, ValueError, KeyError):
        return False


def port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def start() -> dict:
    if not PYTHON.is_file():
        raise RuntimeError("尚未找到项目的 .venv\\Scripts\\python.exe，请先完成环境安装。")
    state = load_state()
    for directory in (RUNTIME, NOTEBOOKS, REPORTS, RUNTIME / "jupyter"):
        directory.mkdir(parents=True, exist_ok=True)
    for name, port in PORTS.items():
        old = state["services"].get(name)
        if old and owned(old):
            if ready(name, old):
                continue
            raise RuntimeError(f"{name} 的本机进程仍在但服务未就绪；不重复启动，请查看 runtime 日志。")
        if not port_available(port):
            raise RuntimeError(f"端口 {port} 已被占用；未接管或停止占用者。")
        token, instance = secrets.token_urlsafe(32), secrets.token_hex(16)
        env = os.environ.copy()
        env.update({"PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"})
        if name == "jupyter":
            env.update({"JUPYTER_RUNTIME_DIR": str(RUNTIME / "jupyter"), "JUPYTER_TOKEN": token})
            args = [str(PYTHON), "-m", "jupyterlab", "--no-browser", "--ServerApp.ip=127.0.0.1",
                    "--ServerApp.port=8888", "--ServerApp.port_retries=0",
                    f"--ServerApp.root_dir={NOTEBOOKS}", "--ServerApp.allow_remote_access=False"]
        else:
            env.update({"NAUTILUS_REPORT_SHUTDOWN_TOKEN": token, "NAUTILUS_REPORT_INSTANCE": instance})
            args = [str(PYTHON), str(Path(__file__).resolve()), "_report-worker"]
        log = RUNTIME / f"{name}.log"
        with log.open("ab") as out:
            proc = subprocess.Popen(args, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        fingerprint = identity(proc.pid)
        if not fingerprint:
            raise RuntimeError(f"{name} 启动后立即退出，请查看 {log}。")
        record = {"pid": proc.pid, "identity": fingerprint, "token": token, "instance": instance,
                  "started_at": dt.datetime.now(dt.timezone.utc).isoformat(), "log": str(log)}
        state["services"][name] = record
        save_state(state)  # Persist ownership before waiting, even if startup fails.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if ready(name, record):
                break
            if proc.poll() is not None:
                raise RuntimeError(f"{name} 未能启动，请查看 {log}。")
            time.sleep(0.5)
        else:
            raise RuntimeError(f"{name} 在等待时间内未就绪；进程身份已记录，请查看 {log}。")
    return state


def status(state: dict | None = None) -> dict:
    state = state or load_state()
    result = {}
    for name, port in PORTS.items():
        record = state["services"].get(name)
        active = bool(record and owned(record))
        result[name] = {"state": "ready" if active and ready(name, record) else "not_ready" if active else "stopped",
                        "pid": record["pid"] if active else None,
                        "url": f"http://127.0.0.1:{port}" + ("/lab/tree/01_official_quickstart.ipynb" if name == "jupyter" else "/official_tearsheet.html")}
    return result


def stop() -> tuple[dict, list[str]]:
    state, failures = load_state(), []
    for name in reversed(PORTS):
        record = state["services"].get(name)
        if not record:
            continue
        if not owned(record):
            # Never target a stale PID, including one reused by another program.
            state["services"].pop(name, None)
            save_state(state)
            continue
        try:
            request(name, record, "/api/shutdown" if name == "jupyter" else "/__shutdown", "POST")
        except (OSError, KeyError):
            pass  # A successful shutdown can close the connection before replying.
        deadline = time.monotonic() + 15
        while owned(record) and time.monotonic() < deadline:
            time.sleep(0.25)
        if owned(record):
            failures.append(f"{name} 未确认退出；保留记录，未强制终止进程。")
        else:
            state["services"].pop(name, None)
            save_state(state)
    return state, failures


def open_browser(state: dict) -> None:
    url = "http://127.0.0.1:8888/lab/tree/01_official_quickstart.ipynb?" + urllib.parse.urlencode({"token": state["services"]["jupyter"]["token"]})
    webbrowser.open(url, new=2)
    webbrowser.open("http://127.0.0.1:8788/official_tearsheet.html", new=2)


def report_worker() -> None:
    token = os.environ.pop("NAUTILUS_REPORT_SHUTDOWN_TOKEN", "")
    instance = os.environ.pop("NAUTILUS_REPORT_INSTANCE", "")
    if not token or not instance:
        raise RuntimeError("报告服务只能由启动器创建。")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(REPORTS), **kwargs)

        def authorized(self):
            return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token)

        def reply(self, code, data):
            body = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if urllib.parse.urlsplit(self.path).path == "/__health":
                return self.reply(200, {"instance": instance}) if self.authorized() else self.reply(403, {"error": "forbidden"})
            resolved = Path(self.translate_path(self.path)).resolve()
            if not resolved.is_relative_to(REPORTS.resolve()):
                return self.reply(403, {"error": "forbidden"})
            return super().do_GET()

        def do_HEAD(self):
            resolved = Path(self.translate_path(self.path)).resolve()
            if not resolved.is_relative_to(REPORTS.resolve()):
                self.send_error(403)
                return
            return super().do_HEAD()

        def do_POST(self):
            if self.path != "/__shutdown" or not self.authorized():
                return self.reply(403, {"error": "forbidden"})
            self.reply(200, {"stopping": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def list_directory(self, path):
            self.send_error(403, "Directory listing disabled")
            return None

        def log_message(self, fmt, *args):
            # Do not log paths, headers, or arbitrary request input.
            print(f"report request handled at {self.log_date_time_string()}", flush=True)

    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

    with Server(("127.0.0.1", PORTS["reports"]), Handler) as server:
        server.serve_forever(poll_interval=0.2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Official NautilusTrader notebook/report browser services")
    parser.add_argument("command", choices=["start", "status", "open", "stop", "_report-worker"])
    command = parser.parse_args().command
    try:
        if command == "_report-worker":
            report_worker()
            return 0
        if command == "status":
            print(json.dumps(status(), ensure_ascii=False, indent=2))
            return 0
        with command_lock():
            if command == "stop":
                state, failures = stop()
            else:
                state, failures = start(), []
                if command == "open":
                    open_browser(state)
            print(json.dumps(status(state), ensure_ascii=False, indent=2))
            for failure in failures:
                print(failure, file=sys.stderr)
            return 1 if failures else 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        # Never expose a traceback containing an authenticated browser URL.
        print(f"本机服务操作失败（{type(exc).__name__}）；请查看 runtime 日志，未强制停止任何进程。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
