"""BAR fast path with a real native margin account and frozen funding inputs."""
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
import hashlib
import importlib.metadata
import json
import time

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import LatencyModel
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig, StrategyConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarType, CustomData, DataType
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import Venue, ClientId
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from .common import RunRequest, VERSION, COMMIT, select_frame, atomic_json
from .event_runner import ResearchEvent, iso
from .event_data import utc_ns
from .native_costs import ScheduledCosts
from .native_models import (SMAState, RiskGate, DeterministicSlippage,
                            NativeInitialization, perpetual_instrument,
                            margin_balances, source_fingerprints, MODEL_VERSION)


def run(config_dict, *, progress_path=None, stop_path=None, environment_id=None,
        mode="fast_backtest", playback_delay_ms=0, **unused):
    if importlib.metadata.version("nautilus_trader") != VERSION:
        raise ValueError("NautilusTrader固定版本不符")
    config = RunRequest.model_validate(config_dict)
    if mode != "fast_backtest" or config.product != "perpetual":
        raise ValueError("此分支仅快速永续BAR回测")
    if config.funding_dataset_id is None:
        raise ValueError("快速永续必须选择绑定行情的完整Funding冻结快照，不以缺失为0")
    if (config.reject_order_every or config.reject_cancel_every or config.cancel_after_events
        or config.order_type != "MARKET" or config.post_only or config.limit_offset_bps
        or config.research_min_score is not None):
        raise ValueError("快速BAR不接受事件专用订单/故障/研究配置")
    combined, requested = select_frame(config)
    from .datasets import load_dataset
    dataset = requested.attrs.get("dataset") or load_dataset(config.dataset_id)[1]
    if dataset.get("product", "spot") != "perpetual":
        raise ValueError("行情数据产品不是perpetual；禁止用现货数据静默冒永续")
    from .funding_data import select_funding_events
    funding_events, funding_source = select_funding_events(config, dataset)
    start_ns = int(pd.Timestamp(config.start, tz="UTC").value)
    end_ns = int(pd.Timestamp(config.end, tz="UTC").value)
    if any(not start_ns <= utc_ns(e["available_at"]) < end_ns for e in funding_events):
        raise ValueError("Funding选择器返回区间外事件")
    instrument = perpetual_instrument(config)
    bar_type = BarType.from_str("BTCUSDT.SIM-1-HOUR-LAST-EXTERNAL")
    bars = [Bar(bar_type, Price(row.open, 2), Price(row.high, 2), Price(row.low, 2),
                Price(row.close, 2), Quantity(row.volume, 6),
                int((row.date + pd.Timedelta(hours=1)).value),
                int((row.date + pd.Timedelta(hours=1)).value))
            for row in combined.itertuples(index=False)]
    initial_price = Decimal(str(combined.iloc[599].close))
    initial_equity = Decimal(str(config.capital))
    risk = RiskGate(config, initial_equity)
    initialization = NativeInitialization(config, risk)
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    module = ScheduledCosts(funding_events, engine.cache, instrument.id)
    stopped = False
    series = []
    peak = initial_equity

    class FastPerpetualStrategy(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig(order_id_tag="FPS"))
            self.sma = SMAState(config.fast_period, config.slow_period)
            self.pending = None
            self.last_price = initial_price
            self.signals = []
            self.decisions = {}
            self.bar_count = 0
            self.current_ma = None

        def on_start(self):
            self.subscribe_bars(bar_type)

        def on_bar(self, bar):
            close = bar.close.as_decimal()
            self.last_price = close
            fast, slow, signal = self.sma.update(close)
            self.current_ma = (fast, slow)
            if bar.ts_init == start_ns:
                self.clock.set_time_alert_ns("bootstrap", start_ns+1, callback=self.bootstrap)
            if bar.ts_init < start_ns+3600*10**9:
                return
            self.bar_count += 1
            account = self.portfolio.account(Venue("SIM"))
            cash, holding, equity, pnl = margin_balances(self.cache, account, instrument, close)
            risk.observe(equity, iso(bar.ts_init))
            if bar.ts_init >= end_ns:
                # The final complete close values the exclusive boundary; it is not another tradable instant.
                return
            if self.pending:
                side, signal_ns = self.pending
                self.pending = None
                self.clock.set_time_alert_ns(f"decision-{bar.ts_init}", bar.ts_init+1,
                    callback=lambda event, s=side, t=signal_ns: self.decide(s, t))
            if signal and bar.volume.as_decimal() > 0:
                self.pending = (signal, bar.ts_init)
                self.signals.append({"time": iso(bar.ts_init), "side": signal})

        def bootstrap(self, event):
            account = self.portfolio.account(Venue("SIM"))
            cash, holding, equity, pnl = margin_balances(self.cache, account, instrument, self.last_price)
            order = initialization.submit(self, instrument, account=account,
                price=self.last_price*(1+Decimal(str(config.slippage_bps))/10000),
                holding=holding, equity=equity, timestamp=iso(event.ts_event))
            if order:
                self.decisions[str(order.client_order_id)] = {
                    "purpose":"INITIALIZATION", "intent_id":"INITIALIZATION",
                    "signal_time":iso(start_ns), "available_at":iso(start_ns),
                    "decision_time":iso(event.ts_event)}

        def decide(self, side, signal_ns):
            if self.cache.orders_open(instrument_id=instrument.id):
                return
            account = self.portfolio.account(Venue("SIM"))
            cash, holding, equity, pnl = margin_balances(self.cache, account, instrument, self.last_price)
            available = account.balance_free(USDT).as_decimal()*Decimal(str(config.sim_leverage))
            risk_price = self.last_price*(1+Decimal(str(config.slippage_bps))/10000)
            if side == "BUY" and holding == 0:
                qty = (available*Decimal(str(config.allocation_pct))/100/risk_price/
                       (1+Decimal(str(config.fee_bps))/10000)).quantize(Decimal(".000001"), rounding=ROUND_DOWN)
            elif side == "SELL" and holding > 0:
                qty = holding.quantize(Decimal(".000001"), rounding=ROUND_DOWN)
            else:
                return
            if qty <= 0 or qty*self.last_price < 10:
                return
            timestamp = iso(self.clock.timestamp_ns())
            if not risk.check(intent_id=f"SMA-{signal_ns}-{side}", side=side, quantity=qty,
                    price=risk_price if side == "BUY" else self.last_price, cash=cash,
                    holding=holding, timestamp=timestamp, equity_override=equity,
                    available_notional=available):
                return
            order = self.order_factory.market(instrument.id, OrderSide[side], instrument.make_qty(qty))
            self.decisions[str(order.client_order_id)] = {"purpose":"STRATEGY",
                "signal_time":iso(signal_ns), "decision_time":timestamp,
                "available_at":iso(self.clock.timestamp_ns()-1)}
            self.submit_order(order)

        def on_stop(self):
            pass

    strategy = FastPerpetualStrategy()
    def pulse(stamp, name):
        return CustomData(DataType(ResearchEvent), ResearchEvent(ts_event=stamp, ts_init=stamp,
            event_id=name, kind="pulse"))
    try:
        engine.add_venue(Venue("SIM"), OmsType.NETTING, AccountType.MARGIN,
            starting_balances=[Money(config.capital, USDT)], base_currency=USDT,
            default_leverage=Decimal(str(config.sim_leverage)), modules=[module],
            fill_model=DeterministicSlippage(config.slippage_bps, config.seed),
            latency_model=LatencyModel(base_latency_nanos=0,
                insert_latency_nanos=config.order_latency_ms*1000000,
                cancel_latency_nanos=config.cancel_latency_ms*1000000),
            bar_execution=True, bar_adaptive_high_low_ordering=False)
        engine.add_instrument(instrument)
        engine.add_strategy(strategy)
        # Register both native data clients before the first streaming run.
        engine.add_data(bars[:599])
        engine.add_data([pulse(bars[0].ts_init, "register-clock")], client_id=ClientId("COSTS"))
        engine.run(streaming=True)
        engine.clear_data()
        by_time = {}
        for bar in bars[599:]:
            by_time.setdefault(bar.ts_init, []).append(bar)
        for event in funding_events:
            stamp = utc_ns(event["available_at"])
            by_time.setdefault(stamp, [])
        if config.order_latency_ms:
            for bar in bars[599:]:
                deadline=bar.ts_init+1+config.order_latency_ms*1000000
                if start_ns<deadline<end_ns:by_time.setdefault(deadline,[])
        times = sorted(by_time)
        processed = 0
        for index, stamp in enumerate(times):
            if stop_path and Path(stop_path).exists():
                stopped = True
                break
            # Cost module settles at ts before strategy orders scheduled for ts+1ns.
            engine.add_data([pulse(stamp, f"settlement-{stamp}")], client_id=ClientId("COSTS"), validate=False)
            if by_time[stamp]:
                engine.add_data(by_time[stamp], validate=False)
            settle_ns=stamp+1 if stamp<end_ns else stamp
            engine.add_data([pulse(settle_ns, f"decision-{stamp}")], client_id=ClientId("COSTS"), validate=False)
            engine.run(streaming=True)
            engine.clear_data()
            processed = index+1
            account = engine.portfolio.account(Venue("SIM"))
            cash, holding, equity, unrealized = margin_balances(engine.cache, account, instrument, strategy.last_price)
            risk.observe(equity, iso(settle_ns))
            peak = max(peak, equity)
            ma = strategy.current_ma
            series.append({"time":iso(settle_ns), "close":float(strategy.last_price),
                "equity":float(equity), "drawdown_pct":float((peak-equity)/peak*100),
                "cash":float(cash), "holding_quantity":float(holding), "holding_value":float(holding*strategy.last_price),
                "unrealized_pnl":float(unrealized), "fast_ma":float(ma[0]) if ma and ma[0] is not None else None,
                "slow_ma":float(ma[1]) if ma and ma[1] is not None else None})
            if progress_path and (processed % max(1, (len(times)+29)//30) == 0):
                atomic_json(Path(progress_path), {"status":"running", "cursor":processed,
                    "total":len(times), "simulation_time":iso(settle_ns), "result":None})
            if playback_delay_ms:
                time.sleep(min(max(0, playback_delay_ms), 1000)/1000)
        engine.end()
        account = engine.portfolio.account(Venue("SIM"))
        cash, holding, equity, unrealized = margin_balances(engine.cache, account, instrument, strategy.last_price)
        orders, fills, raw, order_events = [], [], [], []
        for order in sorted(engine.cache.orders(), key=lambda x: x.ts_init):
            decision = strategy.decisions.get(str(order.client_order_id), {})
            orders.append({"id":str(order.client_order_id), "side":order.side.name,
                "type":order.order_type.name, "status":order.status.name, "quantity":float(order.quantity),
                "filled_quantity":float(order.filled_qty), "average_price":float(order.avg_px) if order.avg_px is not None else None,
                "submitted_at":iso(order.ts_init), "last_event_at":iso(order.ts_last), **decision})
            for event in order.events:
                order_events.append({"order_id":str(order.client_order_id), "type":type(event).__name__,
                    "time":iso(event.ts_event), "reason":getattr(event, "reason", None)})
                if isinstance(event, OrderFilled):
                    if event.commission.currency != USDT: raise ValueError("费用币种不是USDT")
                    raw.append((event.ts_event, event.order_side.name, event.last_qty.as_decimal(), event.last_px.as_decimal(), event.commission.as_decimal()))
                    fills.append({"id":str(event.trade_id), "order_id":str(event.client_order_id), "side":event.order_side.name,
                        "quantity":float(event.last_qty), "price":float(event.last_px), "fee":float(event.commission),
                        "fee_currency":"USDT", "time":iso(event.ts_event), **decision})
        replay_cash, replay_qty, average = initial_equity, Decimal(0), Decimal(0)
        for stamp, side, qty, price, fee in sorted(raw, key=lambda x:x[0]):
            if side == "BUY":
                average = (average*replay_qty+qty*price)/(replay_qty+qty)
                replay_qty += qty
            else:
                replay_cash += qty*(price-average)
                replay_qty -= qty
            replay_cash -= fee
        replay_cash += sum((Decimal(str(e["account_delta"])) for e in module.ledger), Decimal(0))
        if abs(replay_cash-cash)>Decimal(".00001") or abs(replay_qty-holding)>Decimal(".00000001"):
            raise ValueError("原生永续账户与逐成交/Funding重放不一致")
        positions = []
        for index, position in enumerate(engine.cache.positions()+engine.cache.position_snapshots()):
            positions.append({"id":str(position.id)+f"-{index}", "side":position.to_dict().get("entry"),
                "quantity":float(position.quantity), "entry_price":float(position.avg_px_open),
                "exit_price":float(position.avg_px_close) if not position.is_open else None,
                "realized_pnl":float(position.realized_pnl) if position.realized_pnl else 0,
                "unrealized_pnl":float(position.unrealized_pnl(Price(float(strategy.last_price),2))) if position.is_open else 0,
                "status":"OPEN" if position.is_open else "CLOSED", "opened_at":iso(position.ts_opened),
                "closed_at":iso(position.ts_closed) if not position.is_open else None})
        source_hashes, adapter_sha = source_fingerprints("native_runner.py", "fast_perpetual.py", "native_models.py",
            "native_costs.py", "event_runner.py", "common.py", "funding_data.py")
        summary = {"initial_equity":float(initial_equity), "final_equity":float(equity), "net_pnl":float(equity-initial_equity),
            "return_pct":float((equity/initial_equity-1)*100), "max_drawdown_pct":max((p["drawdown_pct"] for p in series), default=0),
            "fees":float(sum((x[4] for x in raw),Decimal(0))), "funding_cost":sum(x["amount"] for x in module.ledger), "gas_cost":0,
            "total_orders":len(orders), "total_fills":len(fills), "closed_positions":sum(p["status"]=="CLOSED" for p in positions),
            "open_positions":sum(p["status"]=="OPEN" for p in positions), "cash":float(cash), "holding_quantity":float(holding),
            "holding_value":float(holding*strategy.last_price), "last_price":float(strategy.last_price), "unrealized_pnl":float(unrealized)}
        result = {"execution_status":"stopped" if stopped else "completed", "summary":summary, "series":series,
            "orders":orders, "fills":fills, "positions":positions, "order_events":order_events, "signals":strategy.signals,
            "risk_decisions":risk.audit, "cost_events":list(module.ledger), "initialization":initialization.report(),
            "initial_holdings":{"USDT":config.capital, "BTC":0, "valuation_price":float(initial_price)},
            "provenance":{"engine":"NautilusTrader", "engine_version":VERSION, "upstream_commit":COMMIT,
                "environment_id":environment_id, "mode":mode, "partial":stopped, "product":"perpetual", "market":"perpetual",
                "instrument":"BTCUSDT.SIM", "sim_leverage":config.sim_leverage, "dataset_id":config.dataset_id,
                "data_sha256":dataset["sha256"], "manifest_sha256":dataset["manifest_sha256"],
                "source_kind":dataset["source_kind"], "source_status":dataset["source_status"], "source_note":dataset["source_note"],
                "license":dataset.get("license"), "source_artifacts":dataset.get("source_artifacts",[]),
                "funding_dataset_id":config.funding_dataset_id, "funding_source":funding_source,
                "funding_data_sha256":funding_source.get("sha256"), "funding":"native_account_scheduled_rate",
                "cost_coverage":{"coverage_status":funding_source["coverage_status"], "provided_funding_events":len(funding_events),
                    "applied_events":len(module.ledger), "missing_is_zero":False},
                "adapter_sha256":adapter_sha, "source_hashes":source_hashes, "execution_model_version":MODEL_VERSION,
                "execution_config":config.model_dump(mode="json"), "config_sha256":hashlib.sha256(json.dumps(config.model_dump(mode="json"),sort_keys=True).encode()).hexdigest(),
                "seed":config.seed, "warmup_bars":600, "selected_bars":strategy.bar_count, "data_rows":len(combined),
                "start":str(config.start), "end_exclusive":str(config.end), "actual_end":series[-1]["time"] if series else None,
                "execution_model":"完整BAR交叉于下一完整BAR可得时点+1ns提交原生市价；决策严格小于end，最后end处完整close只做终值估值；同ts Funding先按已有持仓结算，再处理新单。默认0延迟在决策时间处理已有模拟报价，不额外等待下一小时；非零延迟按原生时钟推进，实际时刻以逐笔成交为准。0bps保留原生BAR分量/tick；正bps官方FillModel全量不利报价替代BAR流动性。",
                "slippage_model":"native BAR default" if config.slippage_bps==0 else f"native custom full-size quote adverse {config.slippage_bps} bps tick-rounded",
                "equity_model":"native USDT margin balance + native position unrealized PnL at latest completed bar close; excludes position notional",
                "initial_inventory_note":"非零initial_btc表示原生启动建仓市价单，费用/滑点计入capital基准；非免费库存、非未知历史成本恢复",
                "funding_timing":"validated immutable coverage [start,end); exact settlement timestamp, native signed position, provided rate/mark; no unavailable future cost",
                "timestamps":"K线date为开盘，available=open+1h是假设，不是历史采集证明；决策为完整bar可得后1ns",
                "product_limitations":"SIM linear long-only margin specification; no exchange liquidation/insurance/ADL reconstruction",
                "account_reconciled":True, "live_trading":False, "ending_pending_signal":strategy.pending is not None}}
        if progress_path:
            atomic_json(Path(progress_path), {"status":result["execution_status"], "cursor":processed,
                "total":len(times), "simulation_time":result["provenance"]["actual_end"], "result":result})
        return result
    finally:
        try: engine.end()
        except Exception: pass
        engine.dispose()
