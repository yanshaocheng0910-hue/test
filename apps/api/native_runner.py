"""One isolated native BacktestEngine per process; no live adapters or credentials."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import time
from collections import deque
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

import pandas as pd

from .common import COMMIT, DATASET_ID, DATA_SHA, EXECUTION_MODEL, VERSION, RunRequest, atomic_json, select_frame


def iso(ns) -> str | None:
    if ns is None or int(ns) == 0:
        return None
    return pd.Timestamp(int(ns), unit="ns", tz="UTC").isoformat()


def number(value):
    return None if value is None else float(value)


def run(config_dict: dict, *, progress_path=None, stop_path=None, environment_id=None, mode="fast_backtest", event_dataset_id=None, playback_delay_ms=0, step_path=None) -> dict:
    if mode in {"event_replay", "paper"}:
        from .event_runner import run as event_run
        return event_run(config_dict, progress_path=progress_path, stop_path=stop_path, environment_id=environment_id, mode=mode, event_dataset_id=event_dataset_id, playback_delay_ms=playback_delay_ms, step_path=step_path)
    if mode != "fast_backtest":
        raise ValueError("本执行器仅支持独立模拟环境，不接受真实账户路由")
    if importlib.metadata.version("nautilus_trader") != VERSION:
        raise ValueError("NautilusTrader 固定版本不符")
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.backtest.models import LatencyModel
    from .native_models import DeterministicSlippage, SMAState, RiskGate, MODEL_VERSION, source_fingerprints
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig, StrategyConfig
    from nautilus_trader.model.currencies import BTC, USDT
    from nautilus_trader.model.data import Bar, BarType
    from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
    from nautilus_trader.model.events import OrderFilled
    from nautilus_trader.model.identifiers import Venue
    from nautilus_trader.model.instruments import CurrencyPair
    from nautilus_trader.model.objects import Money, Price, Quantity
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.trading.strategy import Strategy

    config = RunRequest.model_validate(config_dict)
    if config.product == "perpetual":
        from .fast_perpetual import run as run_perpetual
        return run_perpetual(config.model_dump(mode="json"),progress_path=progress_path,stop_path=stop_path,environment_id=environment_id,mode=mode,playback_delay_ms=playback_delay_ms)
    if config.product != "spot":
        raise ValueError("快速BAR不支持链上Gas产品，请选事件回放或Paper")
    if config.reject_order_every or config.reject_cancel_every or config.cancel_after_events or config.order_type != "MARKET" or config.post_only or config.limit_offset_bps or config.research_min_score is not None:
        raise ValueError("快速BAR环境不接受事件模式订单/故障/研究参数；请使用event_replay或paper")
    combined, requested = select_frame(config)
    from .datasets import load_dataset
    dataset = requested.attrs.get("dataset") or load_dataset(config.dataset_id)[1]
    if dataset.get("product", "spot") != config.product:
        raise ValueError("行情数据产品与执行产品不匹配")
    # Pinned upstream test instrument precision; NOT a historical exchange rule snapshot.
    instrument_spec = CurrencyPair.to_dict(TestInstrumentProvider.btcusdt_binance())
    instrument_spec.update(id="BTCUSDT.SIM", maker_fee=str(Decimal(str(config.fee_bps)) / 10000), taker_fee=str(Decimal(str(config.fee_bps)) / 10000))
    instrument = CurrencyPair.from_dict(instrument_spec)
    bar_type = BarType.from_str("BTCUSDT.SIM-1-HOUR-LAST-EXTERNAL")
    frame = combined.set_index("date")[["open", "high", "low", "close", "volume"]].copy()
    # Original date is bar OPEN. Publish the completed OHLC only at CLOSE, never at OPEN.
    frame.index = frame.index + pd.Timedelta(hours=1)
    # Construct native Bars directly: pandas 3's read-only .values buffer is not
    # accepted by this pinned v1 Cython wrangler. Do not patch upstream packages.
    bars = [Bar(bar_type=bar_type, open=Price(row.open, 2), high=Price(row.high, 2),
        low=Price(row.low, 2), close=Price(row.close, 2), volume=Quantity(row.volume, 6),
        ts_event=int(stamp.value), ts_init=int(stamp.value)) for stamp, row in frame.iterrows()]
    start_close = pd.Timestamp(config.start, tz="UTC") + pd.Timedelta(hours=1)
    first_ns = int(start_close.value)
    initial_price = Decimal(str(float(combined.iloc[599].close)))
    initial_equity = Decimal(str(config.capital)) + Decimal(str(config.initial_btc)) * initial_price
    last_price = Decimal(str(round(float(requested.iloc[-1].close), 2)))
    risk = RiskGate(config, initial_equity)
    stopped = False

    class SMAConfig(StrategyConfig, frozen=True):
        pass

    class SMACrossLong(Strategy):
        def __init__(self):
            super().__init__(SMAConfig(order_id_tag="SMA"))
            self.sma = SMAState(config.fast_period, config.slow_period)
            self.pending = None
            self.signals = []
            self.points = []
            self.decision_by_order = {}

        def on_start(self):
            self.subscribe_bars(bar_type)

        def on_bar(self, bar):
            close = bar.close.as_decimal()
            fast, slow, signal = self.sma.update(close)
            if fast is None:
                return
            within = bar.ts_event >= first_ns
            if within:
                current_account = self.portfolio.account(Venue("SIM"))
                risk.observe(current_account.balance_total(USDT).as_decimal()+current_account.balance_total(BTC).as_decimal()*close, iso(bar.ts_event))
                # Pending signal comes only from the preceding completed bar.
                if self.pending is not None:
                    side, signal_ns = self.pending
                    self.pending = None
                    account = self.portfolio.account(Venue("SIM"))
                    cash = account.balance_total(USDT).as_decimal()
                    btc = account.balance_total(BTC).as_decimal()
                    qty = Decimal(0)
                    if side == OrderSide.BUY and btc == 0:
                        budget = cash * Decimal(str(config.allocation_pct)) / 100
                        qty = (budget / close / (1 + Decimal(str(config.slippage_bps))/10000) / (1 + Decimal(str(config.fee_bps)) / 10000)).quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
                    elif side == OrderSide.SELL and btc > 0:
                        qty = btc.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
                    if qty >= Decimal("0.000001") and qty * close >= Decimal("10") and risk.check(
                        intent_id=f"SMA-{signal_ns}-{side.name}", side=side.name, quantity=qty,
                        price=close*(1+Decimal(str(config.slippage_bps))/10000) if side==OrderSide.BUY else close,
                        cash=cash, holding=btc, timestamp=iso(bar.ts_event)):
                        order = self.order_factory.market(instrument.id, side, instrument.make_qty(qty))
                        self.decision_by_order[str(order.client_order_id)] = {"signal_time": iso(signal_ns), "decision_time": iso(bar.ts_event)}
                        self.submit_order(order)
                if signal and bar.volume.as_decimal() > 0:
                    self.pending = (OrderSide.BUY if signal=="BUY" else OrderSide.SELL, bar.ts_event)
                    self.signals.append({"time": iso(bar.ts_event), "side": signal})
                self.points.append({"time": iso(bar.ts_event), "close": float(close), "fast_ma": float(fast), "slow_ma": float(slow), "ns": bar.ts_event})

        def on_stop(self):
            # Preserve real terminal holdings. Never invent an end-of-window liquidation.
            pass

    engine = BacktestEngine(config=BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    try:
        engine.add_venue(venue=Venue("SIM"), oms_type=OmsType.NETTING, account_type=AccountType.CASH,
            starting_balances=[Money(Decimal(str(config.capital)), USDT), Money(Decimal(str(config.initial_btc)), BTC)],
            base_currency=None, fill_model=DeterministicSlippage(config.slippage_bps, config.seed),
            latency_model=LatencyModel(base_latency_nanos=0, insert_latency_nanos=config.order_latency_ms*1000000, cancel_latency_nanos=config.cancel_latency_ms*1000000) if config.order_latency_ms or config.cancel_latency_ms else None,
            bar_execution=True, bar_adaptive_high_low_ordering=False)
        engine.add_instrument(instrument)
        strategy = SMACrossLong()
        engine.add_strategy(strategy)
        for cursor in range(0, len(bars), 128):
            if stop_path and Path(stop_path).exists():
                stopped = True
                break
            batch = bars[cursor:cursor+128]
            engine.add_data(batch)
            engine.run(streaming=True)
            engine.clear_data()
            if progress_path:
                atomic_json(Path(progress_path), {"status":"running", "cursor":min(cursor+128,len(bars)),"total":len(bars),"simulation_time":iso(batch[-1].ts_init),"result":None})
            if playback_delay_ms:
                time.sleep(min(playback_delay_ms,1000)/1000)
        engine.end()
        last_price = Decimal(str(strategy.points[-1]["close"])) if strategy.points else initial_price

        native_orders = sorted(engine.cache.orders(), key=lambda o: o.ts_init)
        fills = []
        raw_fills = []
        orders = []
        for order in native_orders:
            d = order.to_dict()
            orders.append({"id": str(order.client_order_id), "side": str(order.side.name), "type": str(order.order_type.name),
                "status": str(order.status.name), "quantity": float(order.quantity), "filled_quantity": float(order.filled_qty),
                "average_price": number(order.avg_px), "submitted_at": iso(order.ts_init), "last_event_at": iso(order.ts_last),
                **strategy.decision_by_order.get(str(order.client_order_id), {})})
            events = order.events() if callable(order.events) else order.events
            for event in events:
                if isinstance(event, OrderFilled):
                    if event.commission.currency != USDT:
                        raise ValueError("本回测只支持 USDT 费用；不默默替换币种")
                    raw_fills.append((event.ts_event, event.order_side.name, event.last_qty.as_decimal(), event.last_px.as_decimal(), event.commission.as_decimal()))
                    fills.append({"id": str(event.trade_id), "order_id": str(event.client_order_id), "side": event.order_side.name,
                        "quantity": float(event.last_qty), "price": float(event.last_px), "fee": float(event.commission),
                        "fee_currency": str(event.commission.currency), "time": iso(event.ts_event),
                        **strategy.decision_by_order.get(str(event.client_order_id), {})})
        raw_fills.sort(key=lambda f: f[0])
        fills.sort(key=lambda f: (f["time"], f["id"]))
        cash = Decimal(str(config.capital))
        holding = Decimal(str(config.initial_btc))
        peak = initial_equity
        cursor = 0
        series = []
        for point in strategy.points:
            while cursor < len(raw_fills) and raw_fills[cursor][0] <= point["ns"]:
                _, side, quantity, price, fee = raw_fills[cursor]
                if side == "BUY":
                    cash -= quantity * price + fee
                    holding += quantity
                else:
                    cash += quantity * price - fee
                    holding -= quantity
                cursor += 1
            equity = cash + holding * Decimal(str(point["close"]))
            peak = max(peak, equity)
            series.append({k: v for k, v in point.items() if k != "ns"} | {
                "equity": float(equity), "drawdown_pct": float((peak - equity) / peak * 100),
                "cash": float(cash), "holding_quantity": float(holding), "holding_value": float(holding * Decimal(str(point["close"]))),
            })
        if cursor != len(raw_fills):
            raise ValueError("存在未进入估值时间线的原生成交")
        account = engine.portfolio.account(Venue("SIM"))
        native_cash = account.balance_total(USDT).as_decimal()
        native_holding = account.balance_total(BTC).as_decimal()
        if abs(cash - native_cash) > Decimal("0.00001") or abs(holding - native_holding) > Decimal("0.00000001"):
            raise ValueError(f"原生账户与成交重放不一致：cash_delta={cash-native_cash}, quantity_delta={holding-native_holding}")
        total_equity = native_cash + native_holding * last_price
        positions = []
        all_positions = engine.cache.positions() + engine.cache.position_snapshots()
        for index, position in enumerate(all_positions):
            d = position.to_dict()
            opened = position.is_open
            unrealized = position.unrealized_pnl(Price(float(last_price), 2)) if opened else Money(0, USDT)
            positions.append({"id": str(position.id) + (f"-snapshot-{index}" if index >= len(engine.cache.positions()) else ""),
                "side": d.get("entry", "BUY"), "quantity": float(position.quantity), "entry_price": number(position.avg_px_open),
                "exit_price": number(position.avg_px_close) if not opened else None, "realized_pnl": float(position.realized_pnl) if position.realized_pnl else 0.0,
                "unrealized_pnl": float(unrealized), "status": "OPEN" if opened else "CLOSED", "opened_at": iso(position.ts_opened),
                "closed_at": iso(position.ts_closed) if not opened else None})
        positions.sort(key=lambda p: (p["opened_at"] or "", p["id"]))
        fees = sum((f[4] for f in raw_fills), Decimal(0))
        summary = {"initial_equity": float(initial_equity), "final_equity": float(total_equity), "net_pnl": float(total_equity - initial_equity),
            "return_pct": float((total_equity / initial_equity - 1) * 100),
            "max_drawdown_pct": max((p["drawdown_pct"] for p in series), default=0), "fees": float(fees),
            "total_orders": len(orders), "total_fills": len(fills), "closed_positions": sum(p["status"] == "CLOSED" for p in positions),
            "open_positions": sum(p["status"] == "OPEN" for p in positions), "cash": float(native_cash), "holding_quantity": float(native_holding),
            "holding_value": float(native_holding * last_price), "last_price": float(last_price)}
        result = {"execution_status": "stopped" if stopped else "completed", "risk_decisions": risk.audit, "initial_holdings": {"BTC":config.initial_btc,"USDT":config.capital,"valuation_price":float(initial_price)}, "summary": summary, "series": series, "orders": orders, "fills": fills, "positions": positions, "signals": strategy.signals,
            "provenance": {"engine": "NautilusTrader", "engine_version": VERSION, "upstream_commit": COMMIT,
                "environment_id": environment_id, "mode": mode, "partial": stopped, "execution_model_version": MODEL_VERSION,
                "execution_config": config.model_dump(mode="json"), "config_sha256": hashlib.sha256(json.dumps(config.model_dump(mode="json"),sort_keys=True,separators=(",",":")).encode()).hexdigest(),
                "seed":config.seed, "slippage_model":"native BAR default" if config.slippage_bps==0 else "native custom FillModel full-size synthetic quote at deterministic adverse bps, tick-rounded; replaces BAR liquidity",
                "initial_inventory_note":"初始BTC为原生CashAccount资产余额，不虚构开仓成交；native positions仅反映本次订单导致的交易变化，初始资产收益计入总权益，不宣称已有成本基础",
                "adapter_sha256": source_fingerprints("native_runner.py","native_models.py","common.py")[1], "source_hashes":source_fingerprints("native_runner.py","native_models.py","common.py")[0], "dataset_id": config.dataset_id, "data_sha256": dataset["sha256"],
                "manifest_sha256": dataset["manifest_sha256"], "raw_sha256": dataset.get("raw_sha256"),
                "source_kind": dataset["source_kind"], "license": dataset["license"], "parser_version": dataset.get("parser_version"),
                "source_artifacts": dataset.get("source_artifacts", []),
                "source_status": dataset["source_status"], "source_note": dataset["source_note"], "market": "spot", "instrument": "BTCUSDT.SIM",
                "timestamp_provenance": "event=open+1h/available=bar close为回测假设；下载retrieved_at仅证明本次获取时间，不证明历史实时可得",
                "data_rows": len(combined), "warmup_bars": 600, "selected_bars": len(strategy.points), "start": str(config.start), "end_exclusive": str(config.end),
                "timestamps": "原文件 date 是 UTC 开盘；送入引擎的 ts_event/ts_init=开盘+1h，代表完整收盘才可得（建模假设，非采集实测）",
                "execution_model": EXECUTION_MODEL if config.slippage_bps==0 else f"完整BAR交叉在下一完整BAR提交；Nautilus自定义FillModel以足额合成报价按买方+{config.slippage_bps}bps/卖方-{config.slippage_bps}bps并向不利tick取整撮合，替换BAR分段量，不是实际盘口/冲击；原生成交、费用和账户核对；期末不强平。", "fee_model": "Nautilus MakerTakerFeeModel; configured equal maker/taker bps, commission paid in USDT",
                "instrument_rules": "固定 v1.231.0 TestInstrumentProvider BTCUSDT 精度/min_notional，改为 SIM；非历史交易所规则快照",
                "valuation": "原生成交逐笔重放现金和BTC持有量，每根完整close估值；终值与原生CashAccount现金/资产余额核对",
                "account_reconciled": True, "extra_slippage_model": config.slippage_bps > 0, "random_slippage_probability": 0.0,
                "native_bar_liquidity": "原生 OHLC 分段量；L1 量耗尽时，未成市价余量可能 BUY+1tick/SELL-1tick 续成。不是每笔保证close。",
                "price_tick": float(instrument.price_increment), "funding": "not_applicable", "live_trading": False,
                "ending_pending_signal": strategy.pending is not None,
                "native_report_counts": {"orders": len(engine.trader.generate_orders_report()), "fills": len(engine.trader.generate_fills_report()),
                    "positions": len(engine.trader.generate_positions_report()), "account": len(engine.trader.generate_account_report(Venue("SIM")))}}}
        if progress_path:
            atomic_json(Path(progress_path), {"status":result["execution_status"],"cursor":len(strategy.points)+min(600,len(bars)),"total":len(bars),"simulation_time":strategy.points[-1]["time"] if strategy.points else None,"result":result})
        return result
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    atomic_json(Path(args.output), run(request))


if __name__ == "__main__":
    main()
