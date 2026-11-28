"""User-operated Binance spot worker. NEVER run during local review without venue consent.

Unlike the simulation worker, this module can connect and submit real/test venue
orders after all server-side authorization checks. Configuration/isolated tests are
not an assertion that this unconnected pathway has passed venue acceptance.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

from .common import VERSION, atomic_json, now
from .environments import EnvironmentConfig, authorizations, preflight
from .venue_profiles import assemble_trading_node, build_node_config, get_profile


def checked_authorization(envelope: dict):
    """Recheck server authorization in the isolated worker; no connection here."""
    identifier = envelope.get('environment_id')
    if not isinstance(identifier, str) or str(UUID(identifier)) != identifier:
        raise ValueError('无效环境 ID')
    if os.environ.get('QUANT1_USER_CONFIRMED_ENVIRONMENT') != identifier:
        raise ValueError('缺少用户针对本环境的启动确认；不得直接运行真实 worker')
    config = EnvironmentConfig.model_validate(envelope['config'])
    if config.mode not in {'testnet', 'small_live', 'live'}:
        raise ValueError('真实场所 worker 拒绝模拟环境')
    profile = get_profile(config.venue_profile_id)
    if profile['venue'] != 'binance' or profile['product'] != 'spot':
        raise ValueError('统一策略当前只支持 Binance spot；其他原生配置不冒称已有运行策略')
    inspection = preflight(config)
    if not inspection['ready']:
        raise ValueError('服务器账户、准入、凭证或风险预检未通过；不会连接')
    auth = authorizations().get(config.venue_profile_id, {})
    if envelope.get('authorization_snapshot') != auth or envelope.get('account_ref') != auth.get('account_ref'):
        raise ValueError('服务器账户授权已变更或缺少绑定快照；拒绝连接')
    if auth.get('dedicated_account_confirmed') is not True or not isinstance(auth.get('account_ref'), str) or not auth['account_ref'].strip():
        raise ValueError('必须显式绑定独立专用账户 account_ref 并确认 dedicated_account_confirmed')
    if auth.get('instrument_ids') != ['BTCUSDT.BINANCE']:
        raise ValueError('此运行策略仅支持明确批准的 BTCUSDT.BINANCE 单标的账户')
    r = config.run
    if r.product != 'spot':
        raise ValueError('真实 spot worker 不接受永续或链上模拟产品配置')
    if (r.order_type != 'MARKET' or r.post_only or r.limit_offset_bps or r.research_min_score is not None
            or r.reject_order_every or r.reject_cancel_every or r.cancel_after_events or r.order_latency_ms
            or r.cancel_latency_ms or r.slippage_bps or r.initial_btc):
        raise ValueError('真实执行不接受模拟持仓、撮合/延迟/故障注入参数；余额及成交以场所为准')
    return config, profile, auth


def explicit_credentials(profile, environment):
    """Called only by the user-authorized worker, never by metadata/preflight APIs."""
    result = {field: environment.get(name) for field, name in profile['credential_env_names'].items()}
    if any(not isinstance(result.get(field), str) or not result[field].strip()
           for field in profile['required_credential_fields']):
        raise ValueError('独立账户凭证缺失；不使用上游全局凭证回退')
    return {name: value for name, value in result.items() if value}


def scoped_equity(cash, btc, price):
    return Decimal(str(cash)) + Decimal(str(btc)) * Decimal(str(price))


def verify_balance_cap(config, auth, cash, btc, price):
    """Real balances, not form capital, determine low-balance-account eligibility."""
    equity = scoped_equity(cash, btc, price)
    if equity < 0 or Decimal(str(btc)) < 0 or Decimal(str(cash)) < 0:
        raise ValueError('真实现金账户余额无效')
    if Decimal(str(btc)) * Decimal(str(price)) > Decimal(str(config.run.max_position_notional)):
        raise ValueError('已有真实 BTC 持仓超过授权上限；不自动卖出纠正')
    if config.mode == 'small_live':
        cap = Decimal(str(auth.get('limits', {}).get('capital_cap', 0)))
        if not cap.is_finite() or cap <= 0 or equity > cap:
            raise ValueError('真实 BTC/USDT 范围权益超过低余额账户 capital_cap；拒绝新增交易，不自动转账或平仓')
    return equity


def _json_safe(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False, allow_nan=False))


def execute(envelope: dict):
    """Potentially sends venue orders. Only explicitly user-started worker invokes it."""
    config, profile, auth = checked_authorization(envelope)
    credentials = explicit_credentials(profile, os.environ)
    # Remove ambient native adapter fallbacks in this dedicated subprocess only.
    for name in profile['native_fallback_env_names']:
        os.environ.pop(name, None)
    from nautilus_trader.config import LoggingConfig, StrategyConfig
    from nautilus_trader.model.currencies import BTC, USDT
    from nautilus_trader.model.data import BarType
    from nautilus_trader.model.enums import OrderSide
    from nautilus_trader.model.events import OrderFilled
    from nautilus_trader.model.identifiers import InstrumentId, Venue
    from nautilus_trader.model.objects import Price
    from nautilus_trader.trading.strategy import Strategy
    from msgspec.structs import replace
    from dataclasses import replace as dc_replace
    from .native_models import SMAState, RiskGate, MODEL_VERSION

    identifier = envelope['environment_id']
    instrument_id = InstrumentId.from_str('BTCUSDT.BINANCE')
    venue = Venue('BINANCE')
    bar_type = BarType.from_str('BTCUSDT.BINANCE-1-HOUR-LAST-EXTERNAL')
    progress_path, stop_path = Path(envelope['progress_path']), Path(envelope['stop_path'])
    if stop_path.exists():
        raise ValueError('启动前已收到停止请求；未连接场所')
    bundle = build_node_config(profile, credentials, instrument_ids=[str(instrument_id)],
                               trader_id='QUANT1-' + identifier.replace('-', '')[:8],
                               max_order_notional=config.run.max_order_notional)
    # Suppress noisy upstream debug output; never print bundle.config or credentials.
    bundle = dc_replace(bundle, config=replace(bundle.config, logging=LoggingConfig(log_level='ERROR')))
    loop = asyncio.new_event_loop()
    node = assemble_trading_node(bundle, loop=loop)
    r = config.run

    class LiveSMA(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig(order_id_tag=identifier.replace('-', '')[:8]))
            self.sma = SMAState(r.fast_period, r.slow_period)
            self.risk = None
            self.pending = None
            self.last_bar = 0
            self.quote = None
            self.last_price = None
            self.initial = None
            self.expected_cash = self.expected_btc = None
            self.account_mismatch_since = None
            self.instrument = None
            self.fatal = None
            self.stopping_requested = False
            self.points, self.signals, self.lifecycle = [], [], []
            self.decisions = {}

        def on_start(self):
            self.instrument = self.cache.instrument(instrument_id)
            if self.instrument is None:
                self.fatal = '原生场所未返回批准标的，禁止交易'
                return
            if self.cache.orders_open(venue=venue) or self.cache.orders_inflight(venue=venue):
                self.fatal = '启动对账发现既有在途订单；请先核对专用账户，不接管或重发'
                return
            self.subscribe_quote_ticks(instrument_id)
            self.subscribe_bars(bar_type)

        def balances(self):
            account = self.portfolio.account(venue)
            if account is None:
                raise ValueError('尚无原生账户回报')
            def amount(currency, free=False):
                value = account.balance_free(currency) if free else account.balance_total(currency)
                return Decimal(0) if value is None else value.as_decimal()
            return amount(USDT), amount(BTC), amount(USDT, True), amount(BTC, True)

        def owned_unsettled(self):
            return {str(order.client_order_id): order for order in (
                self.cache.orders_open(instrument_id=instrument_id, strategy_id=self.id)
                + self.cache.orders_inflight(instrument_id=instrument_id, strategy_id=self.id))}

        def on_quote_tick(self, tick):
            self.quote = tick

        def on_bar(self, bar):
            if self.fatal or self.stopping_requested or stop_path.exists():
                return
            # Only monotonically new, closed exchange bars. No latest-open-bar lookahead.
            if bar.ts_event <= self.last_bar or bar.ts_event > self.clock.timestamp_ns():
                return
            self.last_bar = bar.ts_event
            close = bar.close.as_decimal()
            self.last_price = close
            fast, slow, signal = self.sma.update(close)
            try:
                cash, btc, free_cash, free_btc = self.balances()
                equity = verify_balance_cap(config, auth, cash, btc, close)
                if self.initial is None:
                    self.initial = {'cash': cash, 'btc': btc, 'equity': equity}
                    self.risk = RiskGate(r, equity)
                    self.expected_cash, self.expected_btc = cash, btc
                stamp = datetime.fromtimestamp(bar.ts_event / 1e9, timezone.utc).isoformat()
                self.risk.observe(equity, stamp)
                peak = max([self.initial['equity']] + [Decimal(str(p['equity'])) for p in self.points] + [equity])
                self.points.append({'time': stamp, 'close': float(close), 'fast_ma': None if fast is None else float(fast),
                                    'slow_ma': None if slow is None else float(slow), 'cash': float(cash),
                                    'holding_quantity': float(btc), 'holding_value': float(btc * close), 'equity': float(equity),
                                    'drawdown_pct': float((peak-equity)/peak*100) if peak else 0.0})
                if authorizations().get(config.venue_profile_id, {}) != auth:
                    self.fatal = '运行中账户授权已变更；停止当前绑定，不自动切换账户或限额'
                    return
                balance_matches = abs(self.expected_cash-cash) <= Decimal('0.00001') and abs(self.expected_btc-btc) <= Decimal('0.00000001')
                if not balance_matches:
                    self.pending = None
                    self.lifecycle.append({'time':stamp,'type':'IntentBlocked','reason':'account_balance_not_reconciled'})
                    return
                if self.pending is not None:
                    side, signal_time = self.pending
                    self.pending = None
                    if self.owned_unsettled():
                        self.lifecycle.append({'time':stamp,'type':'IntentBlocked','reason':'owned_order_unsettled'})
                    elif self.quote is None or not 0 <= self.clock.timestamp_ns()-self.quote.ts_init <= 5_000_000_000:
                        self.lifecycle.append({'time':stamp,'type':'IntentBlocked','reason':'fresh_quote_required'})
                    else:
                        price = self.quote.ask_price.as_decimal() if side == 'BUY' else self.quote.bid_price.as_decimal()
                        budget = min(free_cash, Decimal(str(r.capital))) * Decimal(str(r.allocation_pct)) / 100
                        quantity = (budget/price/(1+Decimal(str(r.fee_bps))/10000)).quantize(Decimal('0.000001'),rounding=ROUND_DOWN) if side == 'BUY' and btc == 0 else free_btc if side == 'SELL' else Decimal(0)
                        intent_id = f'SMA-{signal_time}-{side}'
                        if quantity > 0 and self.risk.check(intent_id=intent_id, side=side, quantity=quantity, price=price,
                                cash=cash, holding=btc, timestamp=stamp, reserved=cash-free_cash):
                            order = self.order_factory.market(instrument_id, OrderSide.BUY if side == 'BUY' else OrderSide.SELL,
                                                              self.instrument.make_qty(quantity))
                            self.decisions[str(order.client_order_id)] = {'signal_time':signal_time,'decision_time':stamp,'intent_id':intent_id}
                            self.submit_order(order)
                if signal:
                    self.pending = (signal, stamp)
                    self.signals.append({'time':stamp,'side':signal})
            except Exception:
                self.fatal = '真实余额/风险/原生提交处理失败；停止策略并要求核对，不输出可能含敏感字段的异常文本'

        def on_order_event(self, event):
            if isinstance(event, OrderFilled) and self.initial is not None:
                sign = Decimal(1) if event.order_side == OrderSide.BUY else Decimal(-1)
                self.expected_cash -= sign * event.last_qty.as_decimal() * event.last_px.as_decimal()
                self.expected_btc += sign * event.last_qty.as_decimal()
                if event.commission.currency == USDT: self.expected_cash -= event.commission.as_decimal()
                if event.commission.currency == BTC: self.expected_btc -= event.commission.as_decimal()
            self.lifecycle.append({'type':type(event).__name__,'order_id':str(event.client_order_id),
                                   'time':datetime.fromtimestamp(event.ts_event/1e9,timezone.utc).isoformat()})

        def on_stop(self):
            self.stopping_requested = True
            self.pending = None
            # Cancel only this strategy's known working orders; do not auto-flatten holdings.
            for order in self.owned_unsettled().values():
                if order.is_open:
                    self.cancel_order(order)
            self.unsubscribe_bars(bar_type)
            self.unsubscribe_quote_ticks(instrument_id)

    strategy = LiveSMA()
    node.trader.add_strategy(strategy)

    def report(status):
        if strategy.initial is None or strategy.last_price is None:
            return None
        cash, btc, _, _ = strategy.balances()
        orders, fills, positions = [], [], []
        expected_cash, expected_btc = strategy.initial['cash'], strategy.initial['btc']
        fees_by_currency = {}
        for order in node.cache.orders(strategy_id=strategy.id):
            oid = str(order.client_order_id)
            orders.append({'id':oid,'side':order.side.name,'type':order.order_type.name,'status':order.status.name,
                           'quantity':float(order.quantity),'filled_quantity':float(order.filled_qty),
                           'average_price':None if order.avg_px is None else float(order.avg_px),
                           'submitted_at':datetime.fromtimestamp(order.ts_init/1e9,timezone.utc).isoformat(),
                           'last_event_at':datetime.fromtimestamp(order.ts_last/1e9,timezone.utc).isoformat(),
                           **strategy.decisions.get(oid,{})})
            for event in (order.events() if callable(order.events) else order.events):
                if not isinstance(event, OrderFilled):
                    continue
                q, p, fee = event.last_qty.as_decimal(), event.last_px.as_decimal(), event.commission.as_decimal()
                currency = str(event.commission.currency)
                sign = Decimal(1) if event.order_side == OrderSide.BUY else Decimal(-1)
                expected_cash -= sign*q*p
                expected_btc += sign*q
                if currency == 'USDT': expected_cash -= fee
                if currency == 'BTC': expected_btc -= fee
                fees_by_currency[currency] = fees_by_currency.get(currency,Decimal(0))+fee
                fills.append({'id':str(event.trade_id),'order_id':oid,'side':event.order_side.name,'quantity':float(q),
                              'price':float(p),'fee':float(fee),'fee_currency':currency,
                              'time':datetime.fromtimestamp(event.ts_event/1e9,timezone.utc).isoformat(),**strategy.decisions.get(oid,{})})
        for position in node.cache.positions(strategy_id=strategy.id):
            positions.append({'id':str(position.id),'side':position.to_dict().get('entry'),
                              'status':'OPEN' if position.is_open else 'CLOSED','quantity':float(position.quantity),
                              'entry_price':float(position.avg_px_open),
                              'exit_price':None if position.is_open else float(position.avg_px_close),
                              'realized_pnl':float(position.realized_pnl) if position.realized_pnl else 0.0,
                              'unrealized_pnl':float(position.unrealized_pnl(Price(float(strategy.last_price),2))) if position.is_open else 0.0,
                              'opened_at':datetime.fromtimestamp(position.ts_opened/1e9,timezone.utc).isoformat(),
                              'closed_at':None if position.is_open else datetime.fromtimestamp(position.ts_closed/1e9,timezone.utc).isoformat()})
        unresolved = [{'id': key, 'status': order.status.name} for key, order in strategy.owned_unsettled().items()]
        reconciled = (abs(expected_cash-cash) <= Decimal('0.00001') and abs(expected_btc-btc) <= Decimal('0.00000001') and not unresolved)
        equity = scoped_equity(cash, btc, strategy.last_price)
        initial = strategy.initial['equity']
        account_report = node.trader.generate_account_report(venue)
        summary = {'initial_equity':float(initial),'final_equity':float(equity),'net_pnl':float(equity-initial),
                   'return_pct':float((equity/initial-1)*100) if initial else 0.0,
                   'max_drawdown_pct':max((p['drawdown_pct'] for p in strategy.points),default=0.0),
                   'fees':float(fees_by_currency.get('USDT',0)),'total_orders':len(orders),'total_fills':len(fills),
                   'closed_positions':sum(not p.is_open for p in node.cache.positions(strategy_id=strategy.id)),
                   'open_positions':sum(p.is_open for p in node.cache.positions(strategy_id=strategy.id)),
                   'cash':float(cash),'holding_quantity':float(btc),'holding_value':float(btc*strategy.last_price),'last_price':float(strategy.last_price)}
        source_hash = hashlib.sha256(b''.join(Path(__file__).with_name(name).read_bytes() for name in ('venue_worker.py','venue_profiles.py','native_models.py','common.py'))).hexdigest()
        return {'execution_status':status,'summary':summary,'series':strategy.points,'signals':strategy.signals,
                'orders':orders,'fills':fills,'positions':positions,'order_events':strategy.lifecycle,
                'risk_decisions':strategy.risk.audit if strategy.risk else [],'fees_by_currency':{k:float(v) for k,v in fees_by_currency.items()},
                'unsettled_orders':unresolved,'native_account_report':_json_safe(account_report.reset_index().to_dict(orient='records')),
                'provenance':{'engine':'NautilusTrader','engine_version':VERSION,'environment_id':identifier,'mode':config.mode,
                    'venue_profile_id':profile['id'],'account_ref':auth['account_ref'],'source_kind':'venue_testnet' if config.mode=='testnet' else 'venue_live','real_funds':config.mode in {'small_live','live'},
                    'data_sha256':None,'adapter_sha256':source_hash,'execution_model_version':MODEL_VERSION,
                    'execution_model':'官方 Binance spot 外部执行；收盘信号→下一完整bar使用新鲜实时报价风控→市场单；实际成交以场所回报为准',
                    'execution_config':r.model_dump(mode='json'),'account_reconciled':reconciled,'partial':status!='completed',
                    'equity_scope':'仅 BTC/USDT 资产范围权益变化；不是全账户/纯策略PnL，第三币手续费未换算；外部充值/交易会导致核对差异',
                    'fee_scope':'summary.fees仅USDT，其他币种见fees_by_currency，不伪造汇率',
                    'historical_dates_ignored':'真实流不使用历史日期区间；slow_period根实时闭合bar暖机，不补造历史验证记录',
                    'external_validation':'runtime_observation_not_general_venue_acceptance','prior_validation_skipped':config.skip_validation}}

    async def operate():
        task = asyncio.create_task(node.run_async())
        stopping = False
        try:
            while not task.done():
                await asyncio.sleep(1)
                try:
                    if authorizations().get(config.venue_profile_id, {}) != auth:
                        strategy.fatal = '运行中服务器授权变更或撤销；停止旧账户绑定'
                except Exception:
                    strategy.fatal = '运行中无法重新核对服务器授权；停止新增交易'
                observed = report('running')
                if observed and not observed['provenance']['account_reconciled'] and not observed['unsettled_orders']:
                    strategy.account_mismatch_since = strategy.account_mismatch_since or loop.time()
                    if loop.time()-strategy.account_mismatch_since >= 5:
                        strategy.fatal = '空闲账户余额与本策略逐笔成交持续不符；禁止新增风险并要求用户核对'
                else:
                    strategy.account_mismatch_since = None
                if strategy.fatal or stop_path.exists():
                    stopping = True
                    strategy.stopping_requested = True
                    await node.stop_async()
                snapshot = report('stopping' if stopping else 'running')
                atomic_json(progress_path, {'status':'stopping' if stopping else 'running','warmup_bars':len(strategy.sma.closes),
                    'warmup_required':r.slow_period,'simulation_time':None,'observed_at':now(),'result':snapshot})
                if stopping:
                    break
            await task
            if strategy.fatal:
                raise RuntimeError(strategy.fatal)
            if not stopping:
                raise RuntimeError('场所节点意外结束；未标记正常完成，需核对账户')
            final = report('stopped')
            if final is None:
                return {'execution_status':'stopped','summary':{},'orders':[],'fills':[],'series':[],
                        'provenance':{'engine':'NautilusTrader','engine_version':VERSION,'mode':config.mode,
                                      'account_reconciled':False,'partial':True,'note':'未收到足够账户/价格信息，无法证明账户终态'}}
            return final
        finally:
            if not task.done():
                await node.stop_async()
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)

    try:
        node.build()  # This is the explicit user-authorized operational boundary.
        atomic_json(progress_path, {'status':'connecting','external_validation':'not_yet_verified','result':None})
        return loop.run_until_complete(operate())
    finally:
        node.dispose()
        if not loop.is_closed(): loop.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--request', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        envelope = json.loads(Path(args.request).read_text(encoding='utf-8'))
        atomic_json(Path(args.output), execute(envelope))
    except Exception:
        # Venue transport exceptions can contain request/auth material: do not print traceback.
        print('场所 worker 失败：请核对本机授权、账户和运行进度。敏感异常文本已省略；未发布成功结果。')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
