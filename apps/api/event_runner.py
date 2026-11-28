"""Real Nautilus L2/trade/custom-data streaming simulation; never a live adapter."""
import hashlib,json,time
from importlib.metadata import version
from dataclasses import field
from decimal import Decimal,ROUND_DOWN
from itertools import groupby
from pathlib import Path
import pandas as pd
from nautilus_trader.core.data import Data
from nautilus_trader.model.custom import customdataclass
from nautilus_trader.model.data import CustomData,DataType,OrderBookDelta,OrderBookDeltas,BookOrder,TradeTick,Bar,BarType
from nautilus_trader.model.enums import BookAction,BookType,RecordFlag,OrderSide,AggressorSide,AccountType,OmsType,TimeInForce
from nautilus_trader.model.identifiers import Venue,ClientId,TradeId
from nautilus_trader.model.objects import Money,Price,Quantity
from nautilus_trader.model.currencies import BTC,USDT
from nautilus_trader.model.instruments import CurrencyPair,CryptoPerpetual
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.test_kit.providers import TestInstrumentProvider
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FillModel,LatencyModel
from nautilus_trader.config import BacktestEngineConfig,LoggingConfig,StrategyConfig
from nautilus_trader.trading.strategy import Strategy
from .common import RunRequest,atomic_json,VERSION,COMMIT,_retry_permission
from .native_models import SMAState,RiskGate,ExecutionModule,install_fault_client,MODEL_VERSION,source_fingerprints,NativeInitialization,perpetual_instrument,margin_balances
from .event_data import load_event_dataset,list_event_sources,utc_ns,PRIORITY
from .native_costs import ScheduledCosts


@customdataclass
class ResearchEvent(Data):
    event_id: str=""
    kind: str=""
    payload: dict[str, object]=field(default_factory=dict)


def iso(ns):
    return pd.Timestamp(int(ns),unit="ns",tz="UTC").isoformat() if ns else None


def native_event(event,instrument):
    p=event["payload"];ts=utc_ns(event["event_time"]);init=utc_ns(event["available_at"]);kind=event["kind"]
    if kind=="book_snapshot":
        deltas=[OrderBookDelta.clear(instrument.id,p["sequence"],ts,init)]
        levels=[(OrderSide.BUY,x) for x in p["bids"]]+[(OrderSide.SELL,x) for x in p["asks"]]
        for index,(side,(price,qty)) in enumerate(levels):
            flags=int(RecordFlag.F_SNAPSHOT)|(int(RecordFlag.F_LAST) if index==len(levels)-1 else 0)
            deltas.append(OrderBookDelta(instrument.id,BookAction.ADD,BookOrder(side,Price(price,2),Quantity(qty,6),index+1),flags,p["sequence"],ts,init))
        return OrderBookDeltas(instrument.id,deltas)
    if kind=="book_delta":
        side=OrderSide.BUY if p["side"]=="BUY" else OrderSide.SELL
        return OrderBookDelta(instrument.id,BookAction.DELETE if p["quantity"]==0 else BookAction.UPDATE,BookOrder(side,Price(p["price"],2),Quantity(p["quantity"],6),0),int(RecordFlag.F_LAST),p["sequence"],ts,init)
    if kind=="trade":
        return TradeTick(instrument.id,Price(p["price"],2),Quantity(p["quantity"],6),AggressorSide[p["aggressor"]],TradeId(event["id"]),ts,init)
    if kind=="bar":
        return Bar(BarType.from_str("BTCUSDT.SIM-1-HOUR-LAST-EXTERNAL"),Price(p["open"],2),Price(p["high"],2),Price(p["low"],2),Price(p["close"],2),Quantity(p["volume"],6),ts,init)
    return CustomData(DataType(ResearchEvent),ResearchEvent(ts_event=ts,ts_init=init,event_id=event["id"],kind=kind,payload=p))


def read_step_permits(path):
    """A valid zero permit waits intentionally; unreadable/invalid control fails bounded."""
    value=json.loads(_retry_permission(lambda: Path(path).read_text(encoding="utf8")))
    if not isinstance(value,dict) or set(value)!={"permits"}:
        raise ValueError("步进控制须为只含permits的JSON对象")
    permits=value["permits"]
    if isinstance(permits,bool) or not isinstance(permits,int) or not 0<=permits<=2147483647:
        raise ValueError("步进permits须为非负整数")
    return permits


def run(config_dict,*,progress_path=None,stop_path=None,environment_id=None,mode="event_replay",event_dataset_id=None,playback_delay_ms=0,step_path=None):
    if version("nautilus_trader") != VERSION:
        raise RuntimeError("NautilusTrader installed version does not match pinned " + VERSION)
    config=RunRequest.model_validate(config_dict)
    if mode not in {"event_replay","paper"}:raise ValueError("事件执行器仅允许event_replay/paper")
    if config.slippage_bps!=0:raise ValueError("L2事件模式使用原生多档深度冲击，不支持额外BAR bps滑点模型")
    if event_dataset_id is None:event_dataset_id=list_event_sources()[0]["id"]
    document,source=load_event_dataset(event_dataset_id)
    if config.product!=source["product"]:raise ValueError("执行产品必须与事件数据产品一致，不可改标签套用成本")
    margin=config.product=="perpetual"
    events=document["events"]
    groups=[(stamp,list(group)) for stamp,group in groupby(events,key=lambda e:utc_ns(e["available_at"]))]
    first_book=next(e["payload"] for e in events if e["kind"]=="book_snapshot")
    initial_price=Decimal(str((first_book["bids"][0][0]+first_book["asks"][0][0])/2))
    initial_equity=Decimal(str(config.capital))+(Decimal(0) if margin else Decimal(str(config.initial_btc))*initial_price)
    if config.funding_dataset_id is not None:raise ValueError("事件模式使用源内Funding，不接受独立BAR Funding快照")
    risk=RiskGate(config,initial_equity)
    instrument_class=CryptoPerpetual if margin else CurrencyPair
    spec=instrument_class.to_dict(TestInstrumentProvider.btcusdt_perp_binance() if margin else TestInstrumentProvider.btcusdt_binance())
    if margin:spec.update(price_precision=2,price_increment="0.01",size_precision=6,size_increment="0.000001",min_quantity="0.000001",max_quantity="1000000.000000",min_price="0.01",max_price="1000000.00",margin_init="1",margin_maint="0.5")
    spec.update(id="BTCUSDT.SIM",maker_fee=str(Decimal(str(config.fee_bps))/10000),taker_fee=str(Decimal(str(config.fee_bps))/10000))
    instrument=perpetual_instrument(config) if margin else instrument_class.from_dict(spec)
    has_bars="bar" in source["kinds"]
    initialization=NativeInitialization(config,risk)

    class EventStrategy(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig(order_id_tag="EVT"))
            self.sma=SMAState(config.fast_period,config.slow_period)
            self.last_price=initial_price
            self.last_available=None
            self.signals=[];self.research={};self.research_seen=[];self.decisions={};self.placed={}
            self.event_cursor=0;self.intent_sequence=0
        def on_start(self):
            self.subscribe_trade_ticks(instrument.id)
            self.subscribe_order_book_deltas(instrument.id,book_type=BookType.L2_MBP)
            if has_bars:self.subscribe_bars(BarType.from_str("BTCUSDT.SIM-1-HOUR-LAST-EXTERNAL"))
            self.subscribe_data(DataType(ResearchEvent),client_id=ClientId("RESEARCH"))
        def observe(self,price,available):
            self.last_price=Decimal(str(price));self.last_available=available
            fast,slow,signal=self.sma.update(price)
            if signal:
                self.intent_sequence+=1
                intent=f"event-{self.intent_sequence}"
                self.signals.append({"time":iso(available),"side":signal,"intent_id":intent})
                self.clock.set_time_alert_ns(intent,available+1,callback=lambda event,s=signal,a=available,i=intent:self.decide(s,a,i))
        def on_trade_tick(self,tick):
            self.last_price=tick.price.as_decimal();self.last_available=tick.ts_init
            if not has_bars:self.observe(tick.price.as_decimal(),tick.ts_init)
        def on_bar(self,bar):
            self.observe(bar.close.as_decimal(),bar.ts_init)
        def on_order_book_deltas(self,deltas):
            pass
        def on_data(self,data):
            if not isinstance(data,ResearchEvent):return
            if data.kind=="research":
                record={"id":data.event_id,"available_at":iso(data.ts_init),"event_time":iso(data.ts_event),**data.payload}
                self.research[data.payload["category"]]=record;self.research_seen.append(record)
            if data.kind=="pulse" and margin and not initialization.submitted:
                account=self.portfolio.account(Venue("SIM"))
                cash,holding,equity,unrealized=balances(account,self.last_price)
                order=initialization.submit(self,instrument,account=account,price=self.last_price,holding=holding,equity=equity,timestamp=iso(data.ts_init))
                if order:
                    self.decisions[str(order.client_order_id)]={"intent_id":"INITIALIZATION","purpose":"INITIALIZATION","signal_time":iso(data.ts_init-1),"decision_time":iso(data.ts_init),"available_at":iso(data.ts_init-1),"research_ids":[]}
                    self.placed[str(order.client_order_id)]=self.event_cursor
            if data.kind=="pulse" and config.cancel_after_events:
                for order in self.cache.orders_open(instrument_id=instrument.id):
                    if self.event_cursor-self.placed.get(str(order.client_order_id),self.event_cursor)>=config.cancel_after_events and not order.is_pending_cancel:
                        self.cancel_order(order)
        def decide(self,side,available,intent):
            decision=self.clock.timestamp_ns()
            if not available<decision:raise RuntimeError("available_at 必须严格早于 decision_at")
            if self.cache.orders_open(instrument_id=instrument.id):return
            account=self.portfolio.account(Venue("SIM"))
            cash,holding,equity,unrealized=balances(account,self.last_price)
            available_cash=account.balance_free(USDT).as_decimal()
            price=self.last_price
            if side=="BUY" and holding==0:
                qty=(available_cash*Decimal(str(config.sim_leverage))*Decimal(str(config.allocation_pct))/100/price/(1+Decimal(str(config.fee_bps))/10000)).quantize(Decimal("0.000001"),rounding=ROUND_DOWN)
            elif side=="SELL" and holding>0:qty=holding
            else:return
            research=[r for r in self.research.values() if utc_ns(r["available_at"])<decision]
            if config.research_min_score is not None and (not research or min(r["score"] for r in research)<config.research_min_score):
                risk.audit.append({"intent_id":intent,"time":iso(decision),"approved":False,"reasons":["research_unavailable_or_below_threshold"],"research_ids":[r["id"] for r in research]});return
            if qty<=0 or qty*price<10:return
            if not risk.check(intent_id=intent,side=side,quantity=qty,price=price,cash=cash,holding=holding,timestamp=iso(decision),equity_override=equity,available_notional=available_cash*Decimal(str(config.sim_leverage))):return
            order_side=OrderSide.BUY if side=="BUY" else OrderSide.SELL
            if config.order_type=="LIMIT":
                direction=1 if side=="BUY" else -1
                limit_price=(price*(1+direction*Decimal(str(config.limit_offset_bps))/10000)).quantize(Decimal("0.01"))
                order=self.order_factory.limit(instrument.id,order_side,instrument.make_qty(qty),instrument.make_price(limit_price),time_in_force=TimeInForce.GTC,post_only=config.post_only)
            else:
                order=self.order_factory.market(instrument.id,order_side,instrument.make_qty(qty),time_in_force=TimeInForce.IOC)
            self.decisions[str(order.client_order_id)]={"intent_id":intent,"signal_time":iso(available),"decision_time":iso(decision),"available_at":iso(available),"research_ids":[r["id"] for r in research]}
            self.placed[str(order.client_order_id)]=self.event_cursor
            self.submit_order(order)
        def on_stop(self):
            pass

    engine=BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    module=ScheduledCosts(events,engine.cache,instrument.id);strategy=EventStrategy();series=[];stopped=False;cursor=0;peak=initial_equity
    def balances(account,price):
        if not account:return Decimal(str(config.capital)),Decimal(0) if margin else Decimal(str(config.initial_btc)),initial_equity,Decimal(0)
        cash=account.balance_total(USDT).as_decimal()
        if margin:return margin_balances(engine.cache,account,instrument,price)
        holding=account.balance_total(BTC).as_decimal()
        return cash,holding,cash+holding*price,Decimal(0)
    try:
        engine.add_venue(Venue("SIM"),OmsType.NETTING,AccountType.MARGIN if margin else AccountType.CASH,starting_balances=[Money(config.capital,USDT)] if margin else [Money(config.capital,USDT),Money(config.initial_btc,BTC)],base_currency=USDT if margin else None,default_leverage=Decimal(str(config.sim_leverage)),
            modules=[module],fill_model=FillModel(prob_slippage=0,random_seed=config.seed),book_type=BookType.L2_MBP,
            latency_model=LatencyModel(base_latency_nanos=0,insert_latency_nanos=config.order_latency_ms*1000000,cancel_latency_nanos=config.cancel_latency_ms*1000000),
            bar_execution=False,trade_execution=True,liquidity_consumption=True)
        engine.add_instrument(instrument);install_fault_client(engine,module,config);engine.add_strategy(strategy)

        def collect(status):
            account=engine.portfolio.account(Venue("SIM"))
            price=strategy.last_price
            cash,holding,equity,unrealized=balances(account,price)
            orders=[];fills=[];order_events=[];fees=Decimal(0);replay_cash=Decimal(str(config.capital));replay_qty=Decimal(0) if margin else Decimal(str(config.initial_btc))
            raw=[]
            for order in sorted(engine.cache.orders(),key=lambda o:o.ts_init):
                decision=strategy.decisions.get(str(order.client_order_id),{})
                orders.append({"id":str(order.client_order_id),"side":order.side.name,"type":order.order_type.name,"status":order.status.name,"quantity":float(order.quantity),"filled_quantity":float(order.filled_qty),"average_price":float(order.avg_px) if order.avg_px is not None else None,"submitted_at":iso(order.ts_init),"last_event_at":iso(order.ts_last),**decision})
                for event in order.events:
                    row={"order_id":str(order.client_order_id),"type":type(event).__name__,"time":iso(event.ts_event),"reason":getattr(event,"reason",None)}
                    order_events.append(row)
                    if isinstance(event,OrderFilled):
                        fee=event.commission.as_decimal();fees+=fee
                        raw.append((event.ts_event,event.order_side.name,event.last_qty.as_decimal(),event.last_px.as_decimal(),fee))
                        fills.append({"id":str(event.trade_id),"order_id":str(event.client_order_id),"side":event.order_side.name,"quantity":float(event.last_qty),"price":float(event.last_px),"fee":float(fee),"fee_currency":str(event.commission.currency),"time":iso(event.ts_event),**decision})
            average_entry=Decimal(0)
            for ts,side,qty,px,fee in sorted(raw,key=lambda row:row[0]):
                if margin:
                    if side=="BUY":average_entry=(average_entry*replay_qty+qty*px)/(replay_qty+qty)
                    else:replay_cash+=qty*(px-average_entry)
                    replay_cash-=fee
                else:replay_cash+=(qty*px if side=="SELL" else -qty*px)-fee
                replay_qty+=qty if side=="BUY" else -qty
            replay_cash+=sum((Decimal(str(x["account_delta"])) for x in module.ledger),Decimal(0))
            if abs(replay_cash-cash)>Decimal("0.00001") or abs(replay_qty-holding)>Decimal("0.00000001"):raise RuntimeError("原生事件账户与真实成交重放不一致")
            positions=[]
            for i,p in enumerate(engine.cache.positions()+engine.cache.position_snapshots()):
                positions.append({"id":str(p.id)+f"-{i}","side":p.to_dict().get("entry"),"quantity":float(p.quantity),"entry_price":float(p.avg_px_open),"exit_price":float(p.avg_px_close) if not p.is_open else None,"realized_pnl":float(p.realized_pnl) if p.realized_pnl else 0,"unrealized_pnl":float(p.unrealized_pnl(Price(float(price),2))) if p.is_open else 0,"status":"OPEN" if p.is_open else "CLOSED","opened_at":iso(p.ts_opened),"closed_at":iso(p.ts_closed) if not p.is_open else None})
            summary={"initial_equity":float(initial_equity),"final_equity":float(equity),"net_pnl":float(equity-initial_equity),"return_pct":float((equity/initial_equity-1)*100),"max_drawdown_pct":max((x["drawdown_pct"] for x in series),default=0),"fees":float(fees),"total_orders":len(orders),"total_fills":len(fills),"closed_positions":sum(x["status"]=="CLOSED" for x in positions),"open_positions":sum(x["status"]=="OPEN" for x in positions),"cash":float(cash),"holding_quantity":float(holding),"holding_value":float(holding*price),"last_price":float(price),"unrealized_pnl":float(unrealized),"funding_cost":sum(x["amount"] for x in module.ledger if x["kind"]=="funding"),"gas_cost":sum(x["amount"] for x in module.ledger if x["kind"]=="gas")}
            return {"execution_status":status,"summary":summary,"series":list(series),"orders":orders,"fills":fills,"positions":positions,"signals":strategy.signals,"order_events":order_events,"risk_decisions":risk.audit,"research_events":strategy.research_seen,"cost_events":list(module.ledger),
                "initial_holdings":{"BTC":0 if margin else config.initial_btc,"USDT":config.capital,"valuation_price":float(initial_price)},"initialization":initialization.report(),
                "provenance":{"engine":"NautilusTrader","engine_version":VERSION,"upstream_commit":COMMIT,"environment_id":environment_id,"mode":mode,"partial":status=="stopped",
                    "dataset_id":source["id"],"data_sha256":source["sha256"],"manifest_sha256":source["sha256"],"source_kind":source["source_kind"],"source_note":source["source_note"],"is_fixture":source["is_fixture"],"source_status":source.get("source_status","fixture" if source["is_fixture"] else "unverified"),"event_source":source,"source_evidence_sha256":source.get("provenance",{}).get("evidence_sha256"),
                    "actual_start":source["start"],"actual_end":iso(groups[cursor-1][0]) if cursor else None,"requested_source_end":source["end"],"fast_dates_not_applied":True,
                    "adapter_sha256":source_fingerprints("event_runner.py","event_data.py","native_models.py","native_costs.py","common.py","funding_data.py","historical_evidence.py","fast_perpetual.py")[1],"source_hashes":source_fingerprints("event_runner.py","event_data.py","native_models.py","native_costs.py","common.py","funding_data.py","historical_evidence.py","fast_perpetual.py")[0],"execution_model_version":MODEL_VERSION,"execution_config":config.model_dump(mode="json"),"config_sha256":hashlib.sha256(json.dumps(config.model_dump(mode="json"),sort_keys=True).encode()).hexdigest(),"seed":config.seed,
                    "ordering":"available_at,book priority,input order; native strategy decision pulse at available_at+1ns","execution_model":"Nautilus L2_MBP depth/trades with native liquidity consumption; MARKET IOC/ LIMIT GTC; no invented queue position; faults via native simulated client lifecycle events",
                    "signal_observations":"completed bars" if has_bars else "trade tick prices (periods count trades, not 1h bars)","product":config.product,"sim_leverage":config.sim_leverage,"funding":"native_account_scheduled_rate" if margin else "not_applicable_spot","gas":"native_account_explicit_USDT_cost" if config.product=="chain_spot" else "not_applicable","account_reconciled":True,"equity_model":"native_USDT_balance_plus_position_unrealized_PnL_at_last_trade_or_completed_bar" if margin else "native_USDT_balance_plus_BTC_inventory_at_last_trade_or_completed_bar","cost_model":"Funding=settlement-time signed native position * provided mark_price * rate; Gas=explicit provided USDT converted cost; native exchange AccountState adjustment, no post-hoc PnL","product_limitations":"SIM product spec price2/size6; perpetual long-only margin simulation, no exchange liquidation/insurance/ADL model; chain_spot uses L2 matching plus supplied gas, not DEX AMM or real chain transaction","live_trading":False,
                    "research_available_rule":"only available_at<decision_at; absence remains missing","initial_inventory_note":"perpetual nonzero quantity is an explicit native startup order, not free inventory or historical recovery; costs included in capital baseline" if margin else "initial BTC is native cash-account inventory; historical cost basis unknown","cost_coverage":{"provided_funding_events":sum(e["kind"]=="funding" for e in events),"provided_gas_events":sum(e["kind"]=="gas" for e in events),"applied_events":len(module.ledger),"completeness":"Only explicitly supplied cost events are booked; missing cost history is not proof of zero actual costs"},"processed_time_groups":cursor,"total_time_groups":len(groups),"selected_bars":0}}

        if progress_path:atomic_json(Path(progress_path),{"status":"running","cursor":0,"total":len(groups),"simulation_time":None,"result":None})
        for index,(stamp,group) in enumerate(groups):
            while step_path:
                if stop_path and Path(stop_path).exists():break
                permits=read_step_permits(step_path)
                if permits>index:break
                time.sleep(.05)
            if stop_path and Path(stop_path).exists():stopped=True;break
            strategy.event_cursor=index
            for event in group:engine.add_data([native_event(event,instrument)],client_id=ClientId("RESEARCH"),validate=cursor==0)
            pulse=CustomData(DataType(ResearchEvent),ResearchEvent(ts_event=stamp+1,ts_init=stamp+1,event_id=f"decision-pulse-{index}",kind="pulse"))
            engine.add_data([pulse],client_id=ClientId("RESEARCH"),validate=cursor==0);engine.run(streaming=True);engine.clear_data();cursor=index+1
            account=engine.portfolio.account(Venue("SIM"));cash,holding,equity,unrealized=balances(account,strategy.last_price)
            peak=max(peak,equity)
            risk.observe(equity,iso(stamp+1))
            ma=strategy.sma.previous
            series.append({"time":iso(stamp+1),"close":float(strategy.last_price),"equity":float(equity),"drawdown_pct":float((peak-equity)/peak*100),"cash":float(cash),"holding_quantity":float(holding),"holding_value":float(holding*strategy.last_price),"fast_ma":float(ma[0]) if ma else None,"slow_ma":float(ma[1]) if ma else None})
            if progress_path and (step_path or cursor%max(1,(len(groups)+29)//30)==0):atomic_json(Path(progress_path),{"status":"running","cursor":cursor,"total":len(groups),"simulation_time":iso(stamp+1),"result":collect("running")})
            if playback_delay_ms:time.sleep(min(max(0,playback_delay_ms),1000)/1000)
        # Ending a replay is not an invented liquidation or forced successful cancel.
        engine.end()
        result=collect("stopped" if stopped else "completed")
        if progress_path:atomic_json(Path(progress_path),{"status":result["execution_status"],"cursor":cursor,"total":len(groups),"simulation_time":iso(groups[cursor-1][0]+1) if cursor else None,"result":result})
        return result
    finally:
        try:engine.end()
        except Exception:pass
        engine.dispose()
