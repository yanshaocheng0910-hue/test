from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4
from typing import Literal
from decimal import Decimal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[2]
DATASET_ID = "cb31363bf0c19d35af2695aba05858bff28009d4c684bc9f7ccb6bba6cf8be49"
DATA_SHA = "8bcec97919590bd3f44df0bcb8c3f4be4654b9146d99b620558829fcb046cb35"
SOURCE_DIR = Path(r"D:\quant\data\research-datasets") / DATASET_ID
DATA_DIR = ROOT / "data" / "datasets" / DATASET_ID
RUNS_DIR = ROOT / "data" / "runs"
VERSION = "1.231.0"
COMMIT = "27a8e54e7ac3c57d6cbf8891f0283dfbaee97317"
EXECUTION_MODEL = (
    "历史 1h OHLCV → 原生 BAR 模拟。完整 K 线收盘确认交叉，下一根完整 K 线到来时才提交市价单；"
    "原生 BAR 按当时收盘及分段量撮合，不是下一开盘。模拟量耗尽时，市价余量可能按一个 tick 的不利价格续成。"
    "随机滑点概率设为 0，但不等于每笔必按 close 成交；未另加盘口深度/排队或滑点模型。"
    "期末不强制平仓，按最后收盘价估值；仅现货做多、模拟资金、无真实账户。"
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _retry_permission(operation):
    """Windows readers can briefly deny replacement; never retry other I/O errors."""
    deadline = time.monotonic() + 2.0
    delay = 0.01
    while True:
        try:
            return operation()
        except PermissionError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.1)


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.parent / "history"
        backup.mkdir(exist_ok=True)
        backup_path = backup / (path.stem + "-" + uuid4().hex + path.suffix)
        _retry_permission(lambda: shutil.copy2(path, backup_path))
    temporary = path.with_name("." + path.name + ".tmp-" + uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _retry_permission(lambda: os.replace(temporary, path))
    finally:
        temporary.unlink(missing_ok=True)


def checked_bytes(path: Path, expected: str) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError("固定样本文件缺失或不是普通文件")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("固定样本 SHA256 不匹配；不会回退或替换为最新行情")
    return raw


def ensure_dataset() -> None:
    if DATA_DIR.exists():
        return
    manifest = checked_bytes(SOURCE_DIR / "manifest.json", DATASET_ID)
    raw = checked_bytes(SOURCE_DIR / "binance" / "BTC_USDT-1h.feather", DATA_SHA)
    DATA_DIR.parent.mkdir(parents=True, exist_ok=True)
    stage = DATA_DIR.with_name(".stage-" + uuid4().hex)
    stage.mkdir()
    (stage / "binance").mkdir()
    (stage / "manifest.json").write_bytes(manifest)
    (stage / "binance" / "BTC_USDT-1h.feather").write_bytes(raw)
    atomic_json(stage / "local-source.json", {
        "copied_at": now(), "copied_from": str(SOURCE_DIR),
        "source_status": "unverified", "source_note": "旧项目历史文件，来源未登记／未核验；不可冒称已核验交易所行情",
        "original_manifest_sha256": DATASET_ID, "data_sha256": DATA_SHA,
    })
    os.replace(stage, DATA_DIR)


def _read_legacy_dataset() -> pd.DataFrame:
    import io
    ensure_dataset()
    checked_bytes(DATA_DIR / "manifest.json", DATASET_ID)
    raw = checked_bytes(DATA_DIR / "binance" / "BTC_USDT-1h.feather", DATA_SHA)
    frame = pd.read_feather(io.BytesIO(raw))
    if list(frame.columns) != ["date", "open", "high", "low", "close", "volume"]:
        raise ValueError("行情列结构不匹配")
    frame["date"] = pd.to_datetime(frame["date"], utc=True)
    if frame.isna().any().any() or not frame["date"].is_monotonic_increasing or frame["date"].duplicated().any():
        raise ValueError("行情有空值、重复或乱序")
    if not (frame["date"].diff().dropna() == pd.Timedelta(hours=1)).all():
        raise ValueError("行情有 1h 缺口")
    if not ((frame[["open", "high", "low", "close"]] > 0).all().all() and (frame.volume >= 0).all()):
        raise ValueError("行情价格或成交量无效")
    if not ((frame.high >= frame[["open", "close", "low"]].max(axis=1)).all() and (frame.low <= frame[["open", "close", "high"]].min(axis=1)).all()):
        raise ValueError("OHLC 区间不成立")
    return frame


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = Field(default="SMA 双均线实验", min_length=1, max_length=80)
    dataset_id: str = DATASET_ID
    start: date = date(2026, 8, 1)
    end: date = date(2026, 11, 1)
    fast_period: int = Field(default=20, ge=2, le=300, strict=True)
    slow_period: int = Field(default=60, ge=3, le=500, strict=True)
    capital: float = Field(default=10000, ge=100, le=10_000_000, strict=True)
    allocation_pct: float = Field(default=90, ge=1, le=95, strict=True)
    fee_bps: float = Field(default=10, ge=0, le=100, strict=True)

    initial_btc: float = Field(default=0, ge=0, le=100, strict=True)
    slippage_bps: float = Field(default=0, ge=0, le=100, strict=True)
    seed: int = Field(default=42, ge=0, le=2147483647, strict=True)
    account_label: str = Field(default="SIM-CASH", min_length=1, max_length=60)
    max_order_notional: float = Field(default=10000000, ge=10, le=10000000, strict=True)
    max_position_notional: float = Field(default=10000000, ge=10, le=10000000, strict=True)
    max_drawdown_limit_pct: float = Field(default=100, ge=0, le=100, strict=True)
    daily_loss_limit: float = Field(default=10000000, ge=0, le=10000000, strict=True)
    order_latency_ms: int = Field(default=0, ge=0, le=60000, strict=True)
    cancel_latency_ms: int = Field(default=0, ge=0, le=60000, strict=True)
    product: Literal["spot", "perpetual", "chain_spot"] = "spot"
    sim_leverage: float = Field(default=1, ge=1, le=10, strict=True)
    funding_mode: Literal["not_applicable", "event_rate"] = "not_applicable"
    gas_mode: Literal["not_applicable", "event_cost"] = "not_applicable"
    funding_dataset_id: str | None = None
    initial_position_mode: Literal["none", "native_market_at_start"] = "none"
    reject_order_every: int = Field(default=0, ge=0, le=10000, strict=True)
    reject_cancel_every: int = Field(default=0, ge=0, le=10000, strict=True)
    cancel_after_events: int = Field(default=0, ge=0, le=10000, strict=True)
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    limit_offset_bps: float = Field(default=0, ge=-100, le=100, strict=True)
    post_only: bool = Field(default=False, strict=True)
    research_min_score: float | None = Field(default=None, ge=-1, le=1, strict=True)

    @model_validator(mode="after")
    def valid(self):
        self.name = self.name.strip()
        self.account_label = self.account_label.strip()
        if not self.account_label or any(ord(c)<32 for c in self.account_label):
            raise ValueError("模拟账户标签无效")
        if Decimal(str(self.initial_btc)) != Decimal(str(self.initial_btc)).quantize(Decimal("0.000001")):
            raise ValueError("初始 BTC 最多 6 位小数")
        if not self.name or any(ord(c) < 32 for c in self.name):
            raise ValueError("实验名称不能为空或含控制字符")
        import re
        if not re.fullmatch(r"[a-f0-9]{64}", self.dataset_id):
            raise ValueError("固定数据编号格式无效")
        if self.funding_dataset_id is not None and not re.fullmatch(r"[a-f0-9]{64}", self.funding_dataset_id):
            raise ValueError("Funding固定数据编号格式无效")
        if self.product == "perpetual":
            if self.funding_mode != "event_rate" or self.gas_mode != "not_applicable":
                raise ValueError("永续Funding须event_rate，Gas不适用")
            if self.initial_btc > 0 and self.initial_position_mode != "native_market_at_start":
                raise ValueError("永续非零初仓须显式选择native_market_at_start，原生成交启动建仓而非恢复未知历史仓位")
        elif self.sim_leverage != 1 or self.funding_mode != "not_applicable" or self.gas_mode != ("event_cost" if self.product == "chain_spot" else "not_applicable"):
            raise ValueError("现货杠杆必须1；普通spot无Funding/Gas，chain_spot须event_cost")
        if self.product != "perpetual" and (self.initial_position_mode != "none" or self.funding_dataset_id is not None):
            raise ValueError("非永续不可设置Funding快照或永续启动建仓模式")
        if self.post_only and self.order_type != "LIMIT":
            raise ValueError("Post-Only 只适用于限价单")
        if self.fast_period >= self.slow_period:
            raise ValueError("短均线周期必须小于长均线周期")
        if self.start >= self.end:
            raise ValueError("结束日期必须晚于开始日期，结束日不包含在样本中")
        return self


def read_dataset(dataset_id: str = DATASET_ID) -> pd.DataFrame:
    from .datasets import load_dataset
    frame, descriptor = load_dataset(dataset_id)
    frame.attrs["dataset"] = descriptor
    return frame


def select_frame(config: RunRequest) -> tuple[pd.DataFrame, pd.DataFrame]:
    frame = read_dataset(config.dataset_id)
    start = pd.Timestamp(config.start, tz="UTC")
    end = pd.Timestamp(config.end, tz="UTC")
    warmup_start = start - pd.Timedelta(hours=600)
    if warmup_start < frame.date.min() or end > frame.date.max() + pd.Timedelta(hours=1):
        raise ValueError("请求区间或 600 根预热超出固定样本覆盖")
    warm = frame[(frame.date >= warmup_start) & (frame.date < start)].copy()
    requested = frame[(frame.date >= start) & (frame.date < end)].copy()
    expected = int((end - start) / pd.Timedelta(hours=1))
    if len(warm) != 600 or len(requested) != expected or expected < 2:
        raise ValueError("区间或预热数据不完整")
    return pd.concat([warm, requested], ignore_index=True), requested


def metadata() -> dict:
    from .datasets import list_datasets
    from .funding_data import list_funding_sources
    return {
        "engine": {"name": "NautilusTrader", "version": VERSION},
        "strategy": {"id": "sma_cross_long", "name": "SMA 双均线 · 模拟做多",
            "description": "复用旧 C01 的上下穿条件，适配为 SMA 与 Nautilus 原生事件策略；旧 C01 本身使用 EMA，不宣称结果完全相同。"},
        "datasets": list_datasets(),
        "funding_sources": list_funding_sources(),
        "defaults": RunRequest().model_dump(mode="json"),
        "execution_model": EXECUTION_MODEL,
        "execution_parameters": {"initial_btc": {"min":0,"max":100,"default":0}, "slippage_bps":{"min":0,"max":100,"default":0}, "seed":{"min":0,"max":2147483647,"default":42}},
        "execution_capabilities": {"fast_backtest":{"native_engine":True,"initial_inventory":True,"deterministic_slippage":True,"risk_gate":True,"products":["spot","perpetual"],"perpetual_startup_position":"explicit_native_market_order","funding":"native_frozen_schedule_required_for_perpetual","gas":"not_applicable"},"event_replay":{"status":"native_L2_validated","fixture_label_required":True,"depth_impact":True,"latency":True,"partial_fills":True,"native_order_cancel_faults":True,"products":["spot","perpetual","chain_spot"],"funding":"native_scheduled_perpetual_rate","gas":"native_explicit_USDT_chain_cost"},"paper":{"status":"native_replay_validated","step_and_stop":True,"live_data":False}},
        "limitations": ["SMA 做多：现货/永续快速BAR及原生L2事件/Paper模拟；不接真实账户、不发真实订单", "来源状态和许可按所选固定数据版本记录；官方归档校验不等于绝对行情真实或历史实时可得证明", "模拟资金与盈亏不是收益保证", "快速BAR的0bps保留原生分量/tick；正bps为显式全量不利报价模型；事件使用L2深度，不证明真实排队", "期末持仓按最后收盘估值，不伪造平仓", "Funding仅适用perpetual的显式结算事件；Gas仅chain_spot明确USDT折算成本。SIM保证金未实现交易所强平/保险/ADL，链上未实现AMM"],
    }
