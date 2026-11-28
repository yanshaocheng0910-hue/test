"""Shared simulation intent/risk models and native fill-model extensions."""
from __future__ import annotations
from collections import deque
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from nautilus_trader.backtest.models import FillModel
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import BookOrder
from nautilus_trader.model.enums import BookType, OrderSide
from nautilus_trader.model.objects import Price, Quantity

MODEL_VERSION = "quant1-native-execution-v2"


class DeterministicSlippage(FillModel):
    """Official custom-orderbook extension point, not post-hoc PnL adjustment.
    For BAR only. Positive bps replaces BAR liquidity with a disclosed full-size
    synthetic quote at an adverse tick-rounded price. Zero retains native BAR.
    """
    def __init__(self, bps, seed):
        super().__init__(prob_slippage=0.0, random_seed=seed)
        self.bps = Decimal(str(bps))

    def get_orderbook_for_fill_simulation(self, instrument, order, best_bid, best_ask):
        if self.bps == 0:
            return None
        bid = (best_bid.as_decimal() * (1-self.bps/10000)).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        ask = (best_ask.as_decimal() * (1+self.bps/10000)).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        book = OrderBook(instrument.id, BookType.L2_MBP)
        for side, price, order_id in ((OrderSide.BUY,bid,1),(OrderSide.SELL,ask,2)):
            book.add(BookOrder(side, Price(float(price),2), Quantity(float(order.quantity),6),order_id),0,0)
        return book


class SMAState:
    def __init__(self, fast, slow):
        self.fast, self.slow = fast, slow
        self.closes = deque(maxlen=slow)
        self.previous = None

    def update(self, close):
        self.closes.append(Decimal(str(close)))
        if len(self.closes)<self.slow:
            return None, None, None
        fast = sum(list(self.closes)[-self.fast:])/self.fast
        slow = sum(self.closes)/self.slow
        side = None
        if self.previous:
            pf,ps=self.previous
            if fast>slow and pf<=ps: side="BUY"
            elif fast<slow and pf>=ps: side="SELL"
        self.previous=(fast,slow)
        return fast,slow,side


class RiskGate:
    """Shared pre-submit spot checks; adverse limits only stop added risk."""
    def __init__(self, config, initial_equity):
        self.config=config
        self.peak=Decimal(str(initial_equity))
        self.day=None
        self.day_equity=self.peak
        self.audit=[]

    def observe(self, equity, timestamp):
        equity=Decimal(str(equity))
        self.peak=max(self.peak,equity)
        day=timestamp[:10]
        if self.day!=day:
            self.day=day
            self.day_equity=equity

    def check(self, *, intent_id, side, quantity, price, cash, holding, timestamp, reserved=Decimal(0), equity_override=None, available_notional=None):
        c=self.config
        equity=cash+holding*price if equity_override is None else Decimal(str(equity_override))
        self.observe(equity,timestamp)
        notional=quantity*price
        reasons=[]
        if quantity<=0: reasons.append("quantity_non_positive")
        if notional>Decimal(str(c.max_order_notional)): reasons.append("max_order_notional")
        if side=="SELL":
            if quantity>holding: reasons.append("cannot_sell_more_than_reliable_inventory")
        else:
            if (holding+quantity)*price>Decimal(str(c.max_position_notional)): reasons.append("max_position_notional")
            if notional*(1+Decimal(str(c.fee_bps))/10000)>(cash-reserved if available_notional is None else available_notional): reasons.append("insufficient_available_cash")
            dd=(self.peak-equity)/self.peak*100 if self.peak else Decimal(0)
            if dd>Decimal(str(c.max_drawdown_limit_pct)): reasons.append("max_drawdown_limit")
            if self.day_equity-equity>Decimal(str(c.daily_loss_limit)): reasons.append("daily_loss_limit")
        value={"intent_id":intent_id,"time":timestamp,"side":side,"quantity":float(quantity),"price":float(price),
            "notional":float(notional),"equity":float(equity),"approved":not reasons,"reasons":reasons,
            "risk_model_version":MODEL_VERSION}
        self.audit.append(value)
        return not reasons


from nautilus_trader.backtest.modules import SimulationModule
from nautilus_trader.backtest.config import SimulationModuleConfig
from nautilus_trader.backtest.execution_client import BacktestExecClient


class ExecutionModule(SimulationModule):
    """Public simulation-module hook exposes its native simulated exchange."""
    def __init__(self):
        super().__init__(SimulationModuleConfig())
    def process(self, ts_now):
        pass
    def log_diagnostics(self, logger):
        pass
    def reset(self):
        pass


class FaultExecClient(BacktestExecClient):
    """Explicit deterministic simulation faults, through native lifecycle events.
    Never used by a real venue adapter. Normal commands use the native client.
    Rejections happen at the adapter boundary; exchange latency applies to forwarded commands.
    """
    def __init__(self, exchange, msgbus, cache, clock, config):
        super().__init__(exchange=exchange,msgbus=msgbus,cache=cache,clock=clock)
        self.sim_clock=clock
        self.settings=config
        self.submissions=0
        self.cancellations=0
    def submit_order(self, command):
        self.submissions+=1
        if self.settings.reject_order_every and self.submissions%self.settings.reject_order_every==0:
            ts=self.sim_clock.timestamp_ns()
            self.generate_order_submitted(command.strategy_id,command.instrument_id,command.order.client_order_id,ts)
            self.generate_order_rejected(command.strategy_id,command.instrument_id,command.order.client_order_id,"SIMULATION_FAULT: deterministic configured order rejection",ts)
        else:
            super().submit_order(command)
    def cancel_order(self, command):
        self.cancellations+=1
        if self.settings.reject_cancel_every and self.cancellations%self.settings.reject_cancel_every==0:
            self.generate_order_cancel_rejected(command.strategy_id,command.instrument_id,command.client_order_id,command.venue_order_id,"SIMULATION_FAULT: deterministic configured cancel rejection",self.sim_clock.timestamp_ns())
        else:
            super().cancel_order(command)


def install_fault_client(engine, module, config):
    exchange=module.exchange
    old=exchange.exec_client
    client=FaultExecClient(exchange,engine.kernel.msgbus,engine.cache,engine.kernel.clock,config)
    engine.kernel.exec_engine.deregister_client(old)
    exchange.register_client(client)
    engine.kernel.exec_engine.register_client(client)
    return client


def source_fingerprints(*names):
    import hashlib,json
    from pathlib import Path
    root=Path(__file__).parent
    hashes={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
    return hashes,hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(",",":")).encode()).hexdigest()



def perpetual_instrument(config):
    """Shared linear SIM specification; not historical venue rule reconstruction."""
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    spec=CryptoPerpetual.to_dict(TestInstrumentProvider.btcusdt_perp_binance())
    spec.update(id="BTCUSDT.SIM",price_precision=2,price_increment="0.01",size_precision=6,size_increment="0.000001",min_quantity="0.000001",max_quantity="1000000.000000",min_price="0.01",max_price="1000000.00",margin_init="1",margin_maint="0.5",maker_fee=str(Decimal(str(config.fee_bps))/10000),taker_fee=str(Decimal(str(config.fee_bps))/10000))
    return CryptoPerpetual.from_dict(spec)


def margin_balances(cache, account, instrument, price):
    from nautilus_trader.model.currencies import USDT
    cash=account.balance_total(USDT).as_decimal()
    positions=cache.positions_open(instrument_id=instrument.id)
    holding=sum((Decimal(str(p.signed_qty)) for p in positions),Decimal(0))
    unrealized=sum((p.unrealized_pnl(Price(float(price),2)).as_decimal() for p in positions),Decimal(0))
    return cash,holding,cash+unrealized,unrealized


class NativeInitialization:
    """Explicit simulation-start acquisition, never an invented historical position."""
    def __init__(self, config, risk):
        self.config=config;self.risk=risk;self.order=None;self.submitted=False
    def submit(self, strategy, instrument, *, account, price, holding, equity, timestamp):
        if self.submitted:return None
        self.submitted=True
        if self.config.product!="perpetual" or self.config.initial_btc==0:return None
        from nautilus_trader.model.currencies import USDT
        from nautilus_trader.model.enums import TimeInForce
        qty=Decimal(str(self.config.initial_btc));cash=account.balance_total(USDT).as_decimal()
        if qty*price<10:raise ValueError("启动建仓低于原生min_notional 10 USDT")
        if not self.risk.check(intent_id="INITIALIZATION",side="BUY",quantity=qty,price=price,cash=cash,holding=holding,timestamp=timestamp,equity_override=equity,available_notional=account.balance_free(USDT).as_decimal()*Decimal(str(self.config.sim_leverage))):
            raise ValueError("启动建仓被共用风控拒绝: "+",".join(self.risk.audit[-1]["reasons"]))
        self.order=strategy.order_factory.market(instrument.id,OrderSide.BUY,instrument.make_qty(qty),time_in_force=TimeInForce.IOC)
        strategy.submit_order(self.order)
        return self.order
    def report(self):
        order=self.order
        return {"mode":self.config.initial_position_mode,"purpose":"INITIALIZATION","requested_quantity":self.config.initial_btc if self.config.product=="perpetual" else 0,
            "filled_quantity":float(order.filled_qty) if order else 0,"order_id":str(order.client_order_id) if order else None,
            "status":order.status.name if order else "NOT_REQUESTED" if self.config.initial_btc==0 or self.config.product!="perpetual" else "NOT_SUBMITTED",
            "average_price":float(order.avg_px) if order and order.avg_px is not None else None,
            "basis":"capital before actual native startup order; actual fees/slippage included; not recovery of an unknown historical cost basis"}
