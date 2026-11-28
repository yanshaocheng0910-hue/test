"""Immutable BTC/USDT 1h intake; validation concepts reused from legacy market_data.py.
No Freqtrade dependency, mutable merge, live adapter, credentials or gap filling.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import math
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID, uuid4
import httpx
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from .common import ROOT, DATASET_ID, DATA_SHA, atomic_json, now

DATASETS_ROOT = ROOT / "data" / "datasets"
PREVIEWS_ROOT = ROOT / "data" / "dataset-previews"
JOBS_ROOT = ROOT / "data" / "dataset-jobs"
TERMS_PATH = ROOT / "references" / "binance-public-data" / "TERMS_AND_CONDITIONS.md"
TERMS_SHA = "99c4921dbe023cd68c1a447775707d621453cc78aec6ac0bfe2e6c06a5114ee0"
TERMS_URL = "https://raw.githubusercontent.com/binance/binance-public-data/master/TERMS_AND_CONDITIONS.md"
TERMS_RETRIEVED = "2026-11-27T06:40:59.377834+00:00"
PARSER_VERSION = "quant1-btc-1h-v2"
HEADER = ["date", "open", "high", "low", "close", "volume"]
CSV_LIMIT = 2 * 1024 * 1024
MAX_ROWS = 100000
PUBLIC_LICENSE = {
    "id": "CC-BY-NC-SA-4.0", "name": "CC BY-NC-SA 4.0（非商业性使用）", "url": TERMS_URL,
    "note": "官方数据仅限非商用研究；商业使用需另行许可。数据许可不是下载脚本的 MIT 许可。依据 2026-08-26 条款、2026-11-27 保存的快照；不自动证明后续条款未变。",
    "commercial_use_requires_permission": True, "snapshot_sha256": TERMS_SHA, "retrieved_at": TERMS_RETRIEVED,
}
UNKNOWN_LICENSE = {
    "id": "unverified", "name": "来源及使用许可未核验", "url": None,
    "note": "本地/用户提供资料；用户需自行确认使用权。格式和哈希通过不证明来源、许可或行情真实性。",
    "commercial_use_requires_permission": True,
}
PUBLISH_LOCK = threading.RLock()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def plain(path: Path, root: Path):
    path, root = path.absolute(), root.absolute()
    if not path.is_relative_to(root):
        raise ValueError("数据路径越界")
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError("数据路径不允许符号链接/目录联接")
        if part == root:
            break
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("数据文件缺失或不是独立普通文件")
    return path


def bounded_file(path, root, limit):
    plain(path, root)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("数据文件超过大小限制")
    return raw


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("固定数据版本编号无效")
    return value


def uuid_text(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError("编号无效")
    return value


def coverage_fields(frame):
    first, end = frame.date.min(), frame.date.max() + pd.Timedelta(hours=1)
    return {"rows": len(frame), "start": first.isoformat(), "end": end.isoformat(), "warmup_bars": 600,
            "backtest_start_min": (first + pd.Timedelta(hours=600)).ceil("D").strftime("%Y-%m-%d"),
            "backtest_end_max": end.floor("D").strftime("%Y-%m-%d")}


def validate_frame(frame):
    if list(frame.columns) != HEADER or not 624 <= len(frame) <= MAX_ROWS:
        raise ValueError("行情必须为固定六列且至少 624 根（600 根预热 + 1 日），最多 100000 行")
    if not isinstance(frame.date.dtype, pd.DatetimeTZDtype) or str(frame.date.dt.tz) != "UTC":
        raise ValueError("行情时间必须显式 UTC")
    if frame.isna().any().any() or frame.date.duplicated().any() or not frame.date.is_monotonic_increasing:
        raise ValueError("行情含空值、重复或乱序；不会静默排序/去重")
    if any(stamp.minute or stamp.second or stamp.microsecond or stamp.nanosecond for stamp in frame.date):
        raise ValueError("K 线开盘时间必须对齐 UTC 整点")
    if not (frame.date.diff().dropna() == pd.Timedelta(hours=1)).all():
        raise ValueError("行情有 1h 缺口；不会补 K 线")
    if frame.date.max() + pd.Timedelta(hours=1) > pd.Timestamp.now(tz="UTC"):
        raise ValueError("包含未来或尚未闭合的 K 线")
    values = frame[HEADER[1:]].to_numpy(dtype=float)
    if not all(math.isfinite(float(v)) for row in values for v in row):
        raise ValueError("数值必须有限，不能含 NaN/Infinity")
    for row in values:
        for index, value in enumerate(row):
            precision = Decimal("0.000001") if index == 4 else Decimal("0.01")
            dec = Decimal(str(float(value)))
            if dec != dec.quantize(precision) or abs(dec) > (Decimal("1000000000") if index == 4 else Decimal("1000000")):
                raise ValueError("超过原生价格 2 位/数量 6 位精度或范围；不会静默舍入。价格上限 1000000，bar量上限 1000000000")
    if not (frame[HEADER[1:5]] > 0).all().all() or (frame.volume < 0).any():
        raise ValueError("价格必须大于 0，成交量不能为负")
    if (frame.high < frame[["open", "close", "low"]].max(axis=1)).any() or (frame.low > frame[["open", "close", "high"]].min(axis=1)).any():
        raise ValueError("OHLC 高低价关系无效")
    bounds = coverage_fields(frame)
    if bounds["backtest_start_min"] >= bounds["backtest_end_max"]:
        raise ValueError("600 根预热后不足一个完整 UTC 日期区间")
    return frame


def parse_rows(rows, unit):
    values = []
    for line, row in enumerate(rows, 2):
        if len(values) >= MAX_ROWS or len(row) != 6:
            raise ValueError(f"第 {line} 行列数错误或超过行数限制")
        stamp = str(row[0]).strip()
        if unit == "iso":
            if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|\+00:00)", stamp):
                raise ValueError(f"第 {line} 行时间必须为显式 UTC ISO；不会猜时区")
            date = pd.Timestamp(stamp)
        elif unit in {"ms", "us"}:
            if not re.fullmatch(r"\d{1,18}", stamp):
                raise ValueError(f"第 {line} 行时间必须为所选单位整数")
            date = pd.Timestamp(int(stamp), unit=unit, tz="UTC")
        else:
            raise ValueError("time_unit 只支持 iso/ms/us")
        try:
            decimals = [Decimal(str(v)) for v in row[1:]]
            if any(not d.is_finite() for d in decimals):
                raise ValueError("数值必须有限")
            for index, dec in enumerate(decimals):
                precision = Decimal("0.000001") if index == 4 else Decimal("0.01")
                if dec != dec.quantize(precision):
                    raise ValueError("价格限 2 位小数，bar量限 6 位；不会静默舍入")
            numbers = [float(v) for v in decimals]
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise ValueError(f"第 {line} 行数值/原生精度无效：{exc}")
        values.append([date, *numbers])
    frame = pd.DataFrame(values, columns=HEADER)
    if values:
        frame["date"] = pd.to_datetime(frame.date, utc=True)
    return validate_frame(frame)


def parse_csv(raw, unit):
    if len(raw) > CSV_LIMIT or b"\0" in raw:
        raise ValueError("CSV 超过 2 MiB 或含 NUL 字符")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if next(reader, None) != HEADER:
            raise ValueError("CSV 表头必须为 date,open,high,low,close,volume")
        return parse_rows(reader, unit)
    except (UnicodeError, csv.Error, OverflowError, pd.errors.OutOfBoundsDatetime) as exc:
        raise ValueError("CSV 编码、格式或时间范围无效") from exc


def source_description(kind):
    if kind == "binance_public_archive":
        return "官方公开月度归档；ZIP 与官方 CHECKSUM 相符，不代表绝对行情真实性或历史实时可得证明"
    return "用户 CSV 导入，来源及使用许可未核验" if kind == "user_csv" else "旧项目历史文件，来源未登记／未核验"


def legacy_dataset():
    from .common import _read_legacy_dataset
    frame = validate_frame(_read_legacy_dataset())
    return frame, {"id": DATASET_ID, "name": "BTC/USDT · 固定历史副本（来源未核验）", "instrument": "BTCUSDT.SIM",
        "symbol": "BTC/USDT", "timeframe": "1h", "product": "spot", **coverage_fields(frame), "sha256": DATA_SHA,
        "manifest_sha256": DATASET_ID, "raw_sha256": None, "source_kind": "legacy_unknown", "source_status": "unverified",
        "source_note": source_description("legacy_unknown"), "license": UNKNOWN_LICENSE, "validation_status": "valid", "errors": [],
        "parser_version": "legacy-feather-v1", "checksum_status": "local_sha256_matched"}


def load_dataset(dataset_id):
    identifier(dataset_id)
    if dataset_id == DATASET_ID:
        return legacy_dataset()
    base = DATASETS_ROOT / dataset_id
    raw_manifest = bounded_file(base / "manifest.json", DATASETS_ROOT, 2 * 1024 * 1024)
    manifest = json.loads(raw_manifest)
    if digest(raw_manifest) != dataset_id or canonical(manifest) != raw_manifest or manifest.get("schema_version") != 2:
        raise ValueError("固定清单指纹/格式不符")
    if (manifest.get("symbol"), manifest.get("timeframe")) != ("BTC/USDT", "1h") or manifest.get("market") not in {"spot", "perpetual"}:
        raise ValueError("只支持已登记 BTC/USDT 现货/永续 1h 数据")
    payload = None
    names = set()
    for item in manifest["files"]:
        name = item["name"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in names:
            raise ValueError("清单文件名非法或重复")
        names.add(name)
        content = bounded_file(base / name, DATASETS_ROOT, 32 * 1024 * 1024)
        if len(content) != item["bytes"] or digest(content) != item["sha256"]:
            raise ValueError("固定数据文件 SHA256/长度不匹配；不会回退最新行情")
        if name == "data.feather":
            payload = content
    if payload is None or digest(payload) != manifest["data_sha256"]:
        raise ValueError("固定数据正文缺失或指纹不符")
    frame = validate_frame(pd.read_feather(io.BytesIO(payload)))
    if coverage_fields(frame) != manifest["coverage"]:
        raise ValueError("冻结清单覆盖与实际数据不符")
    description = {"id": dataset_id, "name": manifest["name"], "instrument": "BTCUSDT.SIM", "symbol": "BTC/USDT", "timeframe": "1h",
        **manifest["coverage"], "product": manifest["market"], "sha256": manifest["data_sha256"], "manifest_sha256": dataset_id, "raw_sha256": manifest["raw_sha256"],
        "source_kind": manifest["source_kind"], "source_status": manifest["source_status"], "source_note": manifest["source_note"],
        "license": manifest["license"], "validation_status": "valid", "errors": [], "parser_version": manifest["parser_version"],
        "checksum_status": manifest["checksum_status"], "source_artifacts": manifest["source_artifacts"],
        "registered_at": manifest["registered_at"], "content_key": manifest["content_key"], "time_unit": manifest["time_unit"]}
    return frame, description


def list_datasets():
    identifiers = [DATASET_ID]
    if DATASETS_ROOT.exists():
        identifiers += sorted(p.name for p in DATASETS_ROOT.iterdir() if p.is_dir() and re.fullmatch("[0-9a-f]{64}", p.name) and p.name != DATASET_ID)
    items = []
    for dataset_id in identifiers:
        try:
            items.append(load_dataset(dataset_id)[1])
        except Exception as exc:
            items.append({"id": dataset_id, "name": "固定数据不可用 · " + dataset_id[:12], "symbol": "BTC/USDT", "timeframe": "1h",
                "validation_status": "invalid", "errors": [str(exc)[:300]], "source_status": "unverified", "source_kind": "unknown",
                "source_note": "校验失败，不能用于回测；不会自动替换", "license": UNKNOWN_LICENSE, "sha256": None})
    return items


def publish(frame, *, name, raw_files, raw_sha, kind, note, unit, artifacts, market="spot"):
    if market not in {"spot", "perpetual"}:
        raise ValueError("不支持此行情产品")
    validate_frame(frame)
    stream = io.BytesIO()
    frame.to_feather(stream)
    data = stream.getvalue()
    files = {**raw_files, "data.feather": data}
    license_info = PUBLIC_LICENSE if kind == "binance_public_archive" else UNKNOWN_LICENSE
    key = digest(canonical({"data_sha256": digest(data), "raw_sha256": raw_sha, "source_kind": kind,
        "parser_version": PARSER_VERSION, "license": license_info, "time_unit": unit, **({"market":market} if market != "spot" else {})}))
    with PUBLISH_LOCK:
        DATASETS_ROOT.mkdir(parents=True, exist_ok=True)
        for existing in DATASETS_ROOT.iterdir():
            if not existing.is_dir() or not re.fullmatch("[0-9a-f]{64}", existing.name) or existing.name == DATASET_ID:
                continue
            try:
                manifest = json.loads(bounded_file(existing / "manifest.json", DATASETS_ROOT, 2 * 1024 * 1024))
            except (ValueError, OSError):
                continue
            if manifest.get("content_key") == key:
                return load_dataset(existing.name)[1], False
        manifest = {"schema_version": 2, "name": name, "symbol": "BTC/USDT", "timeframe": "1h", "market": market,
            "data_sha256": digest(data), "raw_sha256": raw_sha, "content_key": key, "coverage": coverage_fields(frame),
            "source_kind": kind, "source_status": "official_archive_checksum_verified" if kind == "binance_public_archive" else "unverified",
            "source_note": source_description(kind) + ("；用户备注：" + note if note else ""), "license": license_info,
            "parser_version": PARSER_VERSION, "time_unit": unit, "registered_at": now(), "source_artifacts": artifacts,
            "checksum_status": "official_checksum_matched" if kind == "binance_public_archive" else "local_sha256_only",
            "files": [{"name": filename, "sha256": digest(content), "bytes": len(content)} for filename, content in sorted(files.items())]}
        encoded = canonical(manifest)
        dataset_id = digest(encoded)
        stage = DATASETS_ROOT / (".stage-" + uuid4().hex)
        stage.mkdir()
        for filename, content in files.items():
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", filename):
                raise ValueError("内部文件名不合法")
            (stage / filename).write_bytes(content)
        (stage / "manifest.json").write_bytes(encoded)
        os.replace(stage, DATASETS_ROOT / dataset_id)
        return load_dataset(dataset_id)[1], True


class CSVRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="用户 BTC/USDT 1h CSV", min_length=1, max_length=80)
    csv: str
    source_note: str = Field(default="", max_length=300)
    time_unit: str = "iso"


class FreezeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str
    preview_sha256: str


def preview_csv(request: CSVRequest):
    if not request.name.strip() or any(ord(c) < 32 for c in request.name + request.source_note):
        raise ValueError("名称/来源备注不能为空或含控制字符")
    if request.time_unit not in {"iso", "ms", "us"}:
        raise ValueError("time_unit 只支持 iso/ms/us")
    try:
        raw = request.csv.encode("utf-8")
        (request.name + request.source_note).encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("CSV/备注含非法 Unicode 字符") from exc
    if len(raw) > CSV_LIMIT:
        raise ValueError("CSV 原文超过 2 MiB")
    response = {"id": None, "preview_id": None, "preview_sha256": None, "raw_sha256": digest(raw), "valid": False,
        "rows": 0, "start": None, "end": None, "warmup_bars": 600, "backtest_start_min": None, "backtest_end_max": None,
        "errors": [], "warnings": [], "source_status": "unverified", "source_note": source_description("user_csv") + ("；用户备注：" + request.source_note if request.source_note else ""), "license": UNKNOWN_LICENSE, "sample": []}
    try:
        frame = parse_csv(raw, request.time_unit)
    except (ValueError, TypeError, KeyError) as exc:
        response["errors"] = [str(exc)[:400]]
        return response
    values = {"name": request.name.strip(), "source_note": request.source_note, "time_unit": request.time_unit, "raw_sha256": digest(raw)}
    preview_sha = digest(canonical(values))
    preview_id = str(uuid4())
    base = PREVIEWS_ROOT / preview_id
    base.mkdir(parents=True)
    (base / "original.csv").write_bytes(raw)
    atomic_json(base / "preview.json", {**values, "id": preview_id, "preview_sha256": preview_sha, "created_at": now()})
    response.update(id=preview_id, preview_id=preview_id, preview_sha256=preview_sha, valid=True, **coverage_fields(frame))
    response["sample"] = [{"date": row.date.isoformat(), "open": row.open, "high": row.high, "low": row.low, "close": row.close, "volume": row.volume} for row in frame.head(5).itertuples()]
    return response


def freeze_csv(request: FreezeRequest):
    base = PREVIEWS_ROOT / uuid_text(request.preview_id)
    meta = json.loads(bounded_file(base / "preview.json", PREVIEWS_ROOT, 16384))
    raw = bounded_file(base / "original.csv", PREVIEWS_ROOT, CSV_LIMIT)
    values = {key: meta[key] for key in ("name", "source_note", "time_unit", "raw_sha256")}
    if digest(raw) != meta["raw_sha256"] or digest(canonical(values)) != request.preview_sha256 or meta["preview_sha256"] != request.preview_sha256:
        raise ValueError("预览指纹或原文已变化，请重新预览")
    if (datetime.now(timezone.utc) - datetime.fromisoformat(meta["created_at"])).total_seconds() > 86400:
        raise ValueError("预览已超过 24 小时，请重新上传预览")
    frame = parse_csv(raw, meta["time_unit"])
    dataset, created = publish(frame, name=meta["name"], raw_files={"original.csv": raw}, raw_sha=digest(raw), kind="user_csv",
        note=meta["source_note"], unit=meta["time_unit"], artifacts=[{"kind": "user_upload", "raw_sha256": digest(raw), "received_at": meta["created_at"]}])
    return {"dataset": dataset, "created": created}

class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_month: str = "2025-07"
    end_month: str = "2025-10"


def months_between(start, end):
    def serial(value):
        if not isinstance(value, str) or not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", value):
            raise ValueError("月份必须为 YYYY-MM")
        year, month = map(int, value.split("-"))
        return year * 12 + month - 1
    first, last = serial(start), serial(end)
    current = datetime.now(timezone.utc)
    if first > last or last - first >= 12 or first < 2017 * 12 + 7 or last >= current.year * 12 + current.month - 1:
        raise ValueError("只支持已完成历史月，两端包含，单次最多 12 个月，最早 2017-08")
    return [f"{value // 12:04d}-{value % 12 + 1:02d}" for value in range(first, last + 1)]


def decode_archive(raw: bytes, checksum: bytes, month: str):
    months_between(month, month)
    name = f"BTCUSDT-1h-{month}.zip"
    if len(raw) > CSV_LIMIT or len(checksum) > 4096:
        raise ValueError("归档或 CHECKSUM 超限")
    try:
        match = re.fullmatch(r"([a-fA-F0-9]{64})[ \t]+\*?" + re.escape(name) + r"\s*", checksum.decode("ascii"))
    except UnicodeError as exc:
        raise ValueError("CHECKSUM 编码无效") from exc
    if not match or match[1].lower() != digest(raw):
        raise ValueError("官方 CHECKSUM 与 ZIP 字节不符；整批不发布")
    csv_name = name[:-4] + ".csv"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1 or members[0].filename != csv_name:
                raise ValueError("归档必须只含预期 CSV，不允许目录/路径或额外文件")
            item = members[0]
            if item.flag_bits & 1 or item.file_size > CSV_LIMIT or item.file_size > max(1, item.compress_size) * 200:
                raise ValueError("归档加密、展开过大或压缩比超限")
            if (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("ZIP 不允许符号链接")
            with archive.open(item) as stream:
                data = stream.read(CSV_LIMIT + 1)
            if len(data) != item.file_size or len(data) > CSV_LIMIT:
                raise ValueError("归档展开长度异常")
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise ValueError("ZIP 格式或 CRC 校验失败") from exc
    unit = "us" if month >= "2025-01" else "ms"
    rows = []
    try:
        for row in csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True):
            if len(row) != 12:
                raise ValueError("官方归档每行应为 12 列")
            scale = 1_000_000 if unit == "us" else 1000
            if int(row[6]) != int(row[0]) + 3600 * scale - 1:
                raise ValueError("归档闭合时间与小时周期不符")
            rows.append(row[:6])
    except (UnicodeError, csv.Error, OverflowError) as exc:
        raise ValueError("官方 CSV 格式无效") from exc
    frame = parse_rows(rows, unit)
    start = pd.Timestamp(month + "-01", tz="UTC")
    end = start + pd.offsets.MonthBegin(1)
    if frame.date.min() != start or frame.date.max() + pd.Timedelta(hours=1) != end or len(frame) != int((end-start)/pd.Timedelta(hours=1)):
        raise ValueError("归档月份覆盖不完整或超出请求月")
    return frame, {"raw_sha256": digest(raw), "csv_sha256": digest(data), "time_unit": unit, "rows": len(frame)}


def fetch_public(url, *, limit, deadline, stopping):
    # Caller cannot supply URLs; also validate here so direct use cannot widen the host/path.
    if not re.fullmatch(r"https://data\.binance\.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-20\d{2}-\d{2}\.zip(?:\.CHECKSUM)?", url):
        raise ValueError("下载地址不在固定官方白名单")
    if stopping.is_set() or time.monotonic() >= deadline:
        raise ValueError("下载已停止或超过总时限")
    response_deadline = min(deadline, time.monotonic() + 30)
    content = bytearray()
    # No ambient proxy/auth credentials; no redirects, even to another official path.
    with httpx.Client(timeout=httpx.Timeout(5.0), follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "identity", "User-Agent": "Quant1-local-historical-research/1"}) as response:
            if response.status_code != 200:
                raise ValueError(f"官方下载 HTTP {response.status_code}，未发布数据")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("不接受额外 HTTP 压缩")
            declared = response.headers.get("content-length")
            if declared and (not declared.isdigit() or int(declared) > limit):
                raise ValueError("官方响应大小超限")
            for chunk in response.iter_raw():
                if stopping.is_set() or time.monotonic() >= response_deadline:
                    raise ValueError("下载已停止或超过响应/总时限")
                content.extend(chunk)
                if len(content) > limit:
                    raise ValueError("官方响应大小超限")
    if time.monotonic() >= response_deadline or stopping.is_set():
        raise ValueError("下载已停止或超过响应/总时限")
    return bytes(content)


def download_snapshot(request: DownloadRequest, *, progress, stopping, evidence_dir):
    months = months_between(request.start_month, request.end_month)
    terms = bounded_file(TERMS_PATH, TERMS_PATH.parent, 128 * 1024)
    if digest(terms) != TERMS_SHA:
        raise ValueError("已审条款快照哈希不符；不能自动替换许可依据")
    deadline = time.monotonic() + 240
    frames, artifacts, hashes = [], [], []
    raw_files = {"TERMS_AND_CONDITIONS.md": terms}
    evidence_dir.mkdir(parents=True, exist_ok=True)
    for index, month in enumerate(months):
        if stopping.is_set() or time.monotonic() >= deadline:
            raise ValueError("下载停止/总时限超出；整批不发布")
        filename = f"BTCUSDT-1h-{month}.zip"
        url = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/" + filename
        progress("下载并验证 " + month, index, len(months))
        raw = fetch_public(url, limit=CSV_LIMIT, deadline=deadline, stopping=stopping)
        checksum = fetch_public(url + ".CHECKSUM", limit=4096, deadline=deadline, stopping=stopping)
        fetched_at = now()
        # Evidence may remain on failure; no dataset is visible until the entire batch passes.
        (evidence_dir / filename).write_bytes(raw)
        (evidence_dir / (filename + ".CHECKSUM")).write_bytes(checksum)
        frame, receipt = decode_archive(raw, checksum, month)
        frames.append(frame)
        raw_files[filename] = raw
        raw_files[filename + ".CHECKSUM"] = checksum
        hashes.append({"month": month, "sha256": digest(raw)})
        artifacts.append({"url": url, "checksum_url": url + ".CHECKSUM", "retrieved_at": fetched_at,
            "zip_sha256": digest(raw), "checksum_sha256": digest(checksum), **receipt})
        progress("已验证 " + month, index + 1, len(months))
    combined = validate_frame(pd.concat(frames, ignore_index=True))
    if stopping.is_set() or time.monotonic() >= deadline:
        raise ValueError("下载停止/总时限超出；整批不发布")
    progress("冻结完整数据快照", len(months), len(months))
    dataset, created = publish(combined, name=f"BTC/USDT · 官方归档 {months[0]} 至 {months[-1]}",
        raw_files=raw_files, raw_sha=digest(canonical(hashes)), kind="binance_public_archive", note="", unit="official_month_dependent_ms_us",
        artifacts=artifacts)
    return {"dataset": dataset, "created": created}


class DatasetJobs:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else JOBS_ROOT
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.worker = None
        for path in self.directory.glob("*/job.json"):
            job = json.loads(path.read_text(encoding="utf-8"))
            if job.get("status") in {"queued", "running"}:
                job.update(status="interrupted", finished_at=now(), error="服务重启中断下载；未自动重试，请手动重新发起。")
                atomic_json(path, job)

    def get(self, job_id):
        with self.lock:
            path = self.directory / uuid_text(job_id) / "job.json"
            return json.loads(bounded_file(path, self.directory, 32768))

    def list(self):
        with self.lock:
            return sorted([json.loads(path.read_text(encoding="utf-8")) for path in self.directory.glob("*/job.json")], key=lambda j: j["created_at"], reverse=True)

    def update(self, job_id, **values):
        with self.lock:
            job = self.get(job_id)
            job.update(values)
            atomic_json(self.directory / job_id / "job.json", job)
            return job

    def add(self, request):
        months = months_between(request.start_month, request.end_month)
        with self.lock:
            if self.stopping.is_set():
                raise ValueError("服务退出中，不能新建下载")
            if any(j["status"] in {"queued", "running"} for j in self.list()):
                raise ValueError("已有一个下载任务正在运行，请等待完成")
            job_id = str(uuid4())
            job = {"id": job_id, "status": "queued", "stage": "等待下载", "progress": {"completed": 0, "total": len(months)},
                "created_at": now(), "started_at": None, "finished_at": None, "error": None, "dataset_id": None,
                "config": request.model_dump(), "license": PUBLIC_LICENSE}
            atomic_json(self.directory / job_id / "job.json", job)
            self.worker = threading.Thread(target=self.work, args=(job_id, request), name="public-history-intake", daemon=True)
            self.worker.start()
            return job

    def work(self, job_id, request):
        try:
            self.update(job_id, status="running", started_at=now())
            def progress(stage, completed, total):
                self.update(job_id, stage=stage, progress={"completed": completed, "total": total})
            result = download_snapshot(request, progress=progress, stopping=self.stopping, evidence_dir=self.directory / job_id / "artifacts")
            self.update(job_id, status="completed", stage="已冻结" if result["created"] else "复用相同内容版本", finished_at=now(),
                dataset_id=result["dataset"]["id"], created=result["created"])
        except Exception as exc:
            self.update(job_id, status="interrupted" if self.stopping.is_set() else "failed", stage="未发布完整数据", finished_at=now(), error=str(exc)[:400])

    def close(self):
        self.stopping.set()
        if self.worker:
            self.worker.join(timeout=12)
