"""Own and serve the local Nautilus workbench, without touching D:\\quant.

Only this launcher's instance can be shut down; no PID-only termination.
The worker binds IPv4 loopback. Simulation workers never inherit venue credentials.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.request
import webbrowser

from browser_services import command_lock, identity, owned, port_available

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
STATE = RUNTIME / "workbench-service.json"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PORT = 8790
URL = f"http://127.0.0.1:{PORT}"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def load():
    if not STATE.exists():
        return None
    state = json.loads(STATE.read_text(encoding="utf-8"))
    if state.get("root") != str(ROOT) or state.get("schema") != 1:
        raise RuntimeError("工作台状态文件不匹配；不会接管未知服务。")
    return state


def save(state):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    temp = STATE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STATE)


def control(state, path, method="GET"):
    req = urllib.request.Request(
        URL + path,
        data=b"" if method == "POST" else None,
        headers={"Authorization": "Bearer " + state["token"]},
        method=method,
    )
    with HTTP.open(req, timeout=3) as response:
        return json.loads(response.read(16384))


def ready(state):
    if not state or not owned(state):
        return False
    try:
        return control(state, "/__workbench_health").get("instance") == state["instance"]
    except (OSError, ValueError, KeyError):
        return False


def status(state=None):
    state = state or load()
    active = bool(state and owned(state))
    return {"state": "ready" if ready(state) else "not_ready" if active else "stopped",
            "url": URL, "pid": state["pid"] if active else None,
            "mode": "local-environment-workbench", "log": str(RUNTIME / "workbench.log")}


def start():
    state = load()
    if ready(state):
        return state
    if state and owned(state):
        raise RuntimeError("本机工作台进程仍在但尚未就绪；不重复启动，请查看 runtime/workbench.log。")
    if not port_available(PORT):
        raise RuntimeError(f"端口 {PORT} 已被其他进程占用；不会停止或接管它。")
    if not (ROOT / "apps" / "web" / "dist" / "index.html").exists():
        raise RuntimeError("前端尚未构建：请在 apps/web 下先运行 npm run build。")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    token, instance = secrets.token_urlsafe(32), secrets.token_hex(16)
    # Only OS requirements and explicitly catalogued Quant1 profile credential names.
    # Never forward unrelated AI/exchange keys or native adapter fallback variables.
    sys.path.insert(0, str(ROOT))
    from apps.api.venue_profiles import list_profiles
    allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
               "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "NUMBER_OF_PROCESSORS"}
    allowed.update(name for profile in list_profiles() for name in profile['credential_env_names'].values())
    env = {name: value for name, value in os.environ.items() if name.upper() in allowed}
    # Only the explicit Spot Testnet store; this does not grant execution authorization.
    from local_testnet_credentials import merge_credentials
    merge_credentials(env)
    env.update({"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
                "QUANT_WORKBENCH_CONTROL_TOKEN": token, "QUANT_WORKBENCH_INSTANCE": instance})
    with (RUNTIME / "workbench.log").open("ab") as out:
        process = subprocess.Popen(
            [str(PYTHON), str(Path(__file__).resolve()), "_worker"], cwd=ROOT,
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    fingerprint = identity(process.pid)
    if not fingerprint:
        raise RuntimeError("工作台启动后立即退出，请检查 runtime/workbench.log。")
    state = {"schema": 1, "root": str(ROOT), "pid": process.pid,
             "identity": fingerprint, "token": token, "instance": instance,
             "started_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    save(state)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if ready(state):
            return state
        if process.poll() is not None:
            break
        time.sleep(0.4)
    raise RuntimeError("工作台未能就绪；已保留进程身份与日志，没有影响旧项目。")


def stop():
    state = load()
    if not state or not owned(state):
        return status(state)
    try:
        control(state, "/__workbench_shutdown", "POST")
    except OSError:
        pass
    # Give an in-flight native simulation time to finish and persist results.
    deadline = time.monotonic() + 90
    while owned(state) and time.monotonic() < deadline:
        time.sleep(0.3)
    if owned(state):
        raise RuntimeError("尚未确认工作台退出；未强制结束进程，请等待回测完成后重试。")
    return status(state)


def worker():
    token = os.environ.pop("QUANT_WORKBENCH_CONTROL_TOKEN", "")
    instance = os.environ.pop("QUANT_WORKBENCH_INSTANCE", "")
    if not token or not instance:
        raise RuntimeError("服务只能由本地工作台启动器启动。")
    sys.path.insert(0, str(ROOT))
    import uvicorn
    from starlette.responses import JSONResponse
    from starlette.background import BackgroundTask
    from apps.api.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                         access_log=False, log_level="info"))

    def shutdown():
        server.should_exit = True

    @app.middleware("http")
    async def control_routes(request, call_next):
        path = request.url.path
        if path in ("/__workbench_health", "/__workbench_shutdown"):
            auth = request.headers.get("authorization", "")
            if not hmac.compare_digest(auth, "Bearer " + token):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
            if path == "/__workbench_health" and request.method == "GET":
                return JSONResponse({"instance": instance, "mode": "local-environment-workbench"})
            if path == "/__workbench_shutdown" and request.method == "POST":
                return JSONResponse({"stopping": True}, background=BackgroundTask(shutdown))
            return JSONResponse({"detail": "method not allowed"}, status_code=405)
        return await call_next(request)

    server.run()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "status", "open", "stop", "_worker"], default="open", nargs="?")
    action = parser.parse_args().action
    if action == "_worker":
        worker()
        return
    with command_lock():
        if action in ("start", "open"):
            state = start()
            if action == "open":
                webbrowser.open(URL, new=2)
            result = status(state)
        elif action == "stop":
            result = stop()
        else:
            result = status()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"工作台服务错误: {exc}", file=sys.stderr)
        raise SystemExit(1)
