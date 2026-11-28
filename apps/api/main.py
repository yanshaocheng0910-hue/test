"""Loopback-only web API. Start with the project-owned service controller."""
from __future__ import annotations

import json
import base64
import hashlib
import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .common import ROOT, RUNS_DIR, RunRequest, atomic_json, metadata, now, select_frame
from . import datasets, environments


def load_record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RunManager:
    def __init__(self, directory: Path = RUNS_DIR):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        self.stopping = threading.Event()
        self.process = None
        self.worker = None
        self.recover()

    def recover(self):
        # This is job recovery only, never simulated trade/position recovery.
        for path in sorted(self.directory.glob("*/record.json")):
            record = load_record(path)
            if record.get("status") == "running":
                record.update(status="interrupted", finished_at=now(), error="服务重启：前一次运行没有正常完成；未自动恢复或伪造成功，请新建实验。")
                atomic_json(path, record)
            elif record.get("status") == "queued":
                self.queue.put(record["id"])

    def start(self):
        self.worker = threading.Thread(target=self.work, name="nautilus-backtest-queue", daemon=True)
        self.worker.start()

    def close(self):
        self.stopping.set()
        if self.worker:
            self.worker.join(timeout=15)
        if self.worker and self.worker.is_alive():
            # Only our own Popen object, not a PID scan or another service.
            with self.lock:
                process = self.process
            if process is not None and process.poll() is None:
                process.terminate()
            self.worker.join(timeout=10)

    def add(self, config: RunRequest):
        if self.stopping.is_set():
            raise HTTPException(503, "服务正在退出，不接受新任务")
        if self.queue.qsize() >= 20:
            raise HTTPException(429, "最多允许 20 个待运行任务")
        inspection = environments.preflight(environments.EnvironmentConfig(name=config.name, mode="fast_backtest", run=config))
        if not inspection["ready"]:
            raise HTTPException(422, "; ".join(c["detail"] for c in inspection["checks"] if c["status"] == "blocked"))
        _, selected_frame = select_frame(config)
        descriptor = selected_frame.attrs["dataset"]
        snapshot = {"id": descriptor["id"], "manifest_sha256": descriptor["manifest_sha256"], "data_sha256": descriptor["sha256"]}
        if inspection["dataset_snapshot"].get("funding"):
            snapshot["funding"] = inspection["dataset_snapshot"]["funding"]
        identifier = str(uuid4())
        record = {"id": identifier, "name": config.name, "status": "queued", "created_at": now(),
            "started_at": None, "finished_at": None, "config": config.model_dump(mode="json"),
            "summary": None, "error": None, "provenance": None, "dataset_snapshot": snapshot, "series": [], "orders": [], "fills": [], "positions": []}
        with self.lock:
            atomic_json(self.directory / identifier / "record.json", record)
            self.queue.put(identifier)
        return record

    def path(self, identifier: str) -> Path:
        try:
            if str(UUID(identifier)) != identifier:
                raise ValueError()
        except (ValueError, AttributeError):
            raise HTTPException(404, "实验不存在")
        result = self.directory / identifier / "record.json"
        if not result.is_file():
            raise HTTPException(404, "实验不存在")
        return result

    def get(self, identifier: str):
        with self.lock:
            return load_record(self.path(identifier))

    def list(self):
        with self.lock:
            records = [load_record(path) for path in self.directory.glob("*/record.json")]
        for record in records:
            for field in ("series", "orders", "fills", "positions", "signals"):
                record.pop(field, None)
        return sorted(records, key=lambda r: r["created_at"], reverse=True)

    def update(self, identifier, **changes):
        with self.lock:
            path = self.path(identifier)
            record = load_record(path)
            record.update(changes)
            atomic_json(path, record)
            return record

    def work(self):
        while not self.stopping.is_set():
            try:
                identifier = self.queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if self.stopping.is_set():
                break
            process = None
            try:
                record = self.update(identifier, status="running", started_at=now())
                base = self.directory / identifier
                request_file = base / "request.json"
                result_file = base / "native-result.json"
                atomic_json(request_file, record["config"])
                # No inherited exchange/AI credentials; native runner creates no network client.
                env = {key: value for key, value in os.environ.items() if key.upper() in {
                    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
                    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "APPDATA", "NUMBER_OF_PROCESSORS"}}
                env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
                command = [sys.executable, "-B", "-m", "apps.api.native_runner", "--request", str(request_file), "--output", str(result_file)]
                with (base / "native.log").open("wb") as log:
                    process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                        env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                    with self.lock:
                        self.process = process
                    try:
                        code = process.wait(timeout=180)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=10)
                        raise RuntimeError("原生回测超过 180 秒；已停止本任务子进程，未生成成功结果")
                if code != 0:
                    if self.stopping.is_set():
                        self.update(identifier, status="interrupted", finished_at=now(), error="服务退出中断了本任务；未自动重跑。")
                    else:
                        self.update(identifier, status="failed", finished_at=now(), error="原生回测失败；查看本实验 native.log，结果没有伪装为成功。")
                elif not result_file.is_file():
                    raise RuntimeError("原生进程未产出结果文件")
                else:
                    result = load_record(result_file)
                    if result.get("provenance", {}).get("account_reconciled") is not True or not result.get("series"):
                        raise RuntimeError("原生结果缺少账户核对或有效时间线")
                    provenance = result["provenance"]
                    if provenance.get("dataset_id") != record["config"]["dataset_id"]:
                        raise RuntimeError("原生结果的数据版本与实验配置不一致")
                    expected = record.get("dataset_snapshot")
                    if expected and (provenance.get("data_sha256") != expected["data_sha256"] or provenance.get("manifest_sha256") != expected["manifest_sha256"]):
                        raise RuntimeError("原生结果的数据指纹与提交时快照不一致")
                    if expected and expected.get("funding") and (provenance.get("funding_dataset_id") != expected["funding"]["id"] or provenance.get("funding_data_sha256") != expected["funding"]["sha256"]):
                        raise RuntimeError("原生 Funding 数据与提交时快照不一致")
                    self.update(identifier, status="completed", finished_at=now(), error=None, **result)
            except Exception as error:
                self.update(identifier, status="interrupted" if self.stopping.is_set() else "failed", finished_at=now(), error=str(error)[:500])
            finally:
                with self.lock:
                    self.process = None
                self.queue.task_done()


@asynccontextmanager
async def lifespan(app: FastAPI):
    metadata()  # Corrupt snapshots are listed invalid, not replaced or hidden.
    app.state.dataset_jobs = datasets.DatasetJobs()
    app.state.environments = environments.EnvironmentManager()
    app.state.manager = RunManager()
    app.state.manager.start()
    try:
        yield
    finally:
        app.state.environments.close()
        app.state.manager.close()
        app.state.dataset_jobs.close()


app = FastAPI(title="Quant1 · NautilusTrader 本机回测", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
ALLOWED_HOSTS = {"127.0.0.1:8790", "localhost:8790", "[::1]:8790"}
ALLOWED_ORIGINS = {"http://" + host for host in ALLOWED_HOSTS}


@app.middleware("http")
async def loopback_boundary(request: Request, call_next):
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    client = request.client.host if request.client else None
    if client not in {"127.0.0.1", "::1"} or host not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "仅允许本机固定入口"}, status_code=403)
    if origin is not None and origin not in ALLOWED_ORIGINS:
        return JSONResponse({"detail": "拒绝跨站请求"}, status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "拒绝跨站请求"}, status_code=403)
    if request.method not in {"GET", "HEAD", "POST"}:
        return JSONResponse({"detail": "不支持此方法"}, status_code=405)
    if request.method == "POST" and request.url.path.startswith("/api/"):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"detail": "只接受 JSON"}, status_code=415)
        limit = (8 * 1024 * 1024 if request.url.path == "/api/event-sources" else
                 3 * 1024 * 1024 if request.url.path == "/api/datasets/preview-csv" else 16384)
        declared = request.headers.get("content-length")
        if declared and (not declared.isdigit() or int(declared) > limit):
            return JSONResponse({"detail": "请求体超过此接口限制"}, status_code=413)
        chunks, total = [], 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                return JSONResponse({"detail": "请求体超过此接口限制"}, status_code=413)
            chunks.append(chunk)
        request._body = b"".join(chunks)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/meta")
def meta():
    return metadata()


@app.get("/api/runs")
def runs(request: Request):
    return {"runs": request.app.state.manager.list()}


@app.post("/api/runs", status_code=202)
def create_run(config: RunRequest, request: Request):
    try:
        select_frame(config)
    except ValueError as error:
        raise HTTPException(422, str(error))
    return request.app.state.manager.add(config)


@app.get("/api/runs/{identifier}")
def run_detail(identifier: str, request: Request):
    return request.app.state.manager.get(identifier)



@app.get("/api/datasets")
def dataset_list():
    return {"datasets": datasets.list_datasets()}


@app.post("/api/datasets/preview-csv")
def dataset_preview(config: datasets.CSVRequest):
    try:
        return datasets.preview_csv(config)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error))


@app.post("/api/datasets/freeze-csv")
def dataset_freeze(config: datasets.FreezeRequest):
    try:
        return datasets.freeze_csv(config)
    except (ValueError, OSError, KeyError) as error:
        raise HTTPException(422, str(error))


@app.get("/api/dataset-jobs")
def dataset_jobs(request: Request):
    return {"jobs": request.app.state.dataset_jobs.list()}


@app.post("/api/dataset-jobs", status_code=202)
def dataset_download(config: datasets.DownloadRequest, request: Request):
    try:
        return request.app.state.dataset_jobs.add(config)
    except ValueError as error:
        raise HTTPException(422, str(error))


@app.get("/api/dataset-jobs/{identifier}")
def dataset_job(identifier: str, request: Request):
    try:
        return request.app.state.dataset_jobs.get(identifier)
    except (ValueError, OSError):
        raise HTTPException(404, "数据任务不存在")



@app.get("/api/testnet-acceptance")
def testnet_acceptance():
    from .testnet_evidence import read_evidence
    try:
        return read_evidence()
    except (ValueError, OSError):
        raise HTTPException(503, "测试网验收回执无法读取；未标记通过")


@app.get("/api/environments/capabilities")
def environment_capabilities():
    return environments.capabilities()


@app.get("/api/environments")
def environment_list(request: Request):
    return {"environments": request.app.state.environments.list()}


@app.post("/api/environments", status_code=201)
def environment_create(config: environments.EnvironmentConfig, request: Request):
    return request.app.state.environments.create(config)


@app.post("/api/environments/compare")
def environment_compare(config: environments.CompareRequest, request: Request):
    try:
        return request.app.state.environments.compare(config.ids)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error))


@app.get("/api/funding-sources")
def funding_sources():
    from .funding_data import list_funding_sources
    return {"funding_sources": list_funding_sources()}


@app.get("/api/event-sources")
def event_sources():
    from .event_data import list_event_sources
    return {"event_sources": list_event_sources()}


@app.post("/api/event-sources", status_code=201)
def event_source_import(document: dict):
    from .event_data import register_event_dataset
    try:
        return register_event_dataset(document)
    except (ValueError, OSError, TypeError, KeyError) as error:
        raise HTTPException(422, str(error))


@app.get("/api/environments/{identifier}")
def environment_detail(identifier: str, request: Request):
    try:
        return request.app.state.environments.get(identifier)
    except (ValueError, OSError):
        raise HTTPException(404, "环境不存在或记录不可读")


@app.get("/api/environments/{identifier}/preflight")
def environment_preflight(identifier: str, request: Request):
    record = environment_detail(identifier, request)
    return environments.preflight(environments.EnvironmentConfig.model_validate(record["config"]))


@app.post("/api/environments/{identifier}/start", status_code=202)
def environment_start(identifier: str, config: environments.StartRequest, request: Request):
    try:
        return request.app.state.environments.start(identifier, config.confirmation)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error))


@app.post("/api/environments/{identifier}/stop", status_code=202)
def environment_stop(identifier: str, request: Request):
    try:
        return request.app.state.environments.stop(identifier)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error))


@app.get("/api/environments/{identifier}/export")
def environment_export(identifier: str, request: Request):
    record = environment_detail(identifier, request)
    return JSONResponse(record, headers={"Content-Disposition": f'attachment; filename="environment-{identifier}.json"'})


@app.get("/api/environments/{identifier}/export-package")
def environment_export_package(identifier: str, request: Request):
    # JSON transport is compatible with local download managers that intercept
    # AJAX ZIP responses and return an empty HTTP 204. Preserve the exact bytes.
    raw = environments.export_zip(environment_detail(identifier, request))
    return {"filename": f"environment-{identifier}.zip", "content_type": "application/zip",
            "encoding": "base64", "sha256": hashlib.sha256(raw).hexdigest(),
            "data": base64.b64encode(raw).decode("ascii")}


@app.get("/api/environments/{identifier}/export.zip")
def environment_export_bundle(identifier: str, request: Request):
    record = environment_detail(identifier, request)
    return Response(environments.export_zip(record), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="environment-{identifier}.zip"'})


@app.get("/{asset_path:path}")
def frontend(asset_path: str):
    if asset_path.startswith("api/"):
        raise HTTPException(404, "接口不存在")
    dist = ROOT / "apps" / "web" / "dist"
    candidate = (dist / asset_path).resolve()
    if not candidate.is_relative_to(dist.resolve()):
        raise HTTPException(404, "文件不存在")
    if candidate.is_file():
        return FileResponse(candidate, media_type={
            ".js": "application/javascript", ".mjs": "application/javascript", ".css": "text/css",
            ".html": "text/html", ".svg": "image/svg+xml", ".json": "application/json",
            ".woff2": "font/woff2", ".woff": "font/woff",
        }.get(candidate.suffix.lower()))
    index = dist / "index.html"
    if not index.is_file():
        return JSONResponse({"detail": "前端尚未构建；API 已可用"}, status_code=503)
    return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-store"})
