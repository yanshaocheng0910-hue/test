"""One-shot, explicitly authorized native Spot Testnet acceptance; never mainnet.

Run --execute-testnet only after consent. At most three unique order submissions,
15 virtual USDT target / 20 cap. No mutation retries, no credential logging.
REST is GET-only independent verification; all order mutations use TradingNode.
"""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
from dataclasses import replace as dc_replace
from decimal import Decimal, ROUND_DOWN
import hashlib
import hmac
import json
import os
from pathlib import Path
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_testnet_credentials import load_credentials, NAMES
from apps.api.common import atomic_json

D = Decimal
CAP, TARGET = D('20'), D('15')
RECEIPT = ROOT / 'output' / 'testnet-native-acceptance.json'
LOCK = ROOT / 'runtime' / 'testnet-native-acceptance.lock'
PUBLIC = {'/api/v3/time', '/api/v3/exchangeInfo', '/api/v3/depth'}
SIGNED = {'/api/v3/account', '/api/v3/openOrders', '/api/v3/order', '/api/v3/myTrades', '/api/v3/allOrders'}


class GuardError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise GuardError(code)


def floor_step(value, step):
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def resting_plan(bid, filters):
    price = floor_step(bid * D('0.97'), D(filters['PRICE_FILTER']['tickSize']))
    quantity = floor_step(TARGET / price, D(filters['LOT_SIZE']['stepSize']))
    minimum = D(filters.get('NOTIONAL', filters.get('MIN_NOTIONAL', {})).get('minNotional', '0'))
    require(minimum <= price * quantity <= CAP and quantity > 0, 'limit_size_not_feasible')
    return price, quantity


def balance_map(account):
    return {x['asset']: D(x['free']) + D(x['locked']) for x in account['balances']}


def expected_deltas(fills):
    delta = {'BTC': D(0), 'USDT': D(0)}
    for f in fills:
        sign = D(1) if f['side'] == 'BUY' else D(-1)
        delta['BTC'] += sign * D(f['quantity'])
        delta['USDT'] -= sign * D(f['quantity']) * D(f['price'])
        cur = f['fee_currency']
        delta[cur] = delta.get(cur, D(0)) - D(f['fee'])
    return delta


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ReadOnlyTestnet:
    def __init__(self, credentials):
        self.credentials = credentials
        self.clock = None
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def get(self, path, params=None):
        require(path in PUBLIC | SIGNED, 'readonly_path_not_allowed')
        params, headers = dict(params or {}), {}
        if path in SIGNED:
            require(self.clock is not None, 'clock_not_checked')
            params.update(timestamp=self.clock[0] + int((time.monotonic()-self.clock[1])*1000), recvWindow=5000)
            encoded = urllib.parse.urlencode(params)
            query = encoded + '&signature=' + hmac.new(self.credentials[NAMES[1]].encode(), encoded.encode(), hashlib.sha256).hexdigest()
            headers['X-MBX-APIKEY'] = self.credentials[NAMES[0]]
        else:
            query = urllib.parse.urlencode(params)
        req = urllib.request.Request('https://testnet.binance.vision'+path+('?' + query if query else ''), headers=headers, method='GET')
        try:
            with self.http.open(req, timeout=15) as response:
                raw = response.read(2_000_001)
                require(len(raw) <= 2_000_000, 'response_too_large')
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            raise GuardError(path + '_HTTP_' + str(exc.code)) from None
        except urllib.error.URLError as exc:
            raise GuardError(path + '_' + type(exc.reason).__name__) from None

    async def read(self, path, params=None):
        for attempt in range(2):
            try:
                return await asyncio.to_thread(self.get, path, params)
            except GuardError as exc:
                # Only read-only connection timeout: one bounded retry, fresh signature.
                if attempt or not str(exc).endswith('_TimeoutError'):
                    raise
                await asyncio.sleep(1)


def save(receipt):
    atomic_json(RECEIPT, receipt)


async def wait_for(predicate, timeout, stage):
    deadline = time.monotonic() + timeout
    while not predicate():
        require(time.monotonic() < deadline, stage + '_timeout')
        await asyncio.sleep(.1)


def run(resume=False):
    from msgspec.structs import replace
    from nautilus_trader.config import LoggingConfig, StrategyConfig
    from nautilus_trader.model.identifiers import InstrumentId, Venue, ClientOrderId
    from nautilus_trader.model.objects import Quantity
    from nautilus_trader.model.enums import OrderSide
    from nautilus_trader.model.events import OrderFilled
    from nautilus_trader.model.currencies import BTC, USDT
    from nautilus_trader.trading.strategy import Strategy
    from apps.api.venue_profiles import get_profile, build_node_config, assemble_trading_node
    from apps.api.spot_testnet_stream import SpotTestnetHmacExecFactory

    # A used receipt is a durable one-shot latch, not a request to silently retry.
    if RECEIPT.exists():
        old = json.loads(RECEIPT.read_text(encoding='utf-8'))
        if old.get('orders'):
            require(resume and len(old['orders']) == 2 and old.get('previous_failure',old.get('failure')) == 'market_buy_fill_timeout'
                and old.get('final_open_order_count') == 0 , 'previous_order_attempt_requires_review')
        backup = RECEIPT.with_name('testnet-native-before-' + uuid.uuid4().hex[:8] + '.json')
        backup.write_bytes(RECEIPT.read_bytes())
    receipt = {'schema': 1, 'scope': 'bounded_native_spot_testnet_acceptance',
        'started_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'status': 'preflight', 'passed': False,
        'engine': 'NautilusTrader', 'engine_version': '1.231.0', 'symbol': 'BTCUSDT',
        'execution': 'TradingNode + official Binance adapter + application HMAC stream compatibility',
        'target_notional_usdt': '15', 'max_order_notional_usdt': '20', 'max_order_submissions': 3,
        'real_funds': False, 'mainnet_accessed': False, 'native_node_started': False,
        'orders': [], 'fills': [], 'lifecycle': [], 'checks': {}, 'stage': 'credentials',
        'limitations': ['受控连接/执行验收，不是 SMA 策略运行证明或实盘授权。',
            '测试网深度是本次观测；未访问主网盘口，不声称实测两网价差。',
            '免费测试资产、撮合流动性和重置机制不能代表主网。',
            '手续费按实际回报记录；零费用不证明非零费用实测。']}
    if resume:
        require(RECEIPT.exists() and len(old.get('orders', [])) == 2, 'no_recoverable_run')
        receipt = old
        receipt.setdefault('previous_failure', receipt.get('failure'))
        receipt.pop('failure', None)
        receipt.pop('final_reconciliation_failed', None)
        receipt['recovery_started_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
        receipt['status'] = 'recovering'
        receipt['limitations'].append('首次 quote-quantity 买单本地停在部分成交；恢复节点重新查询场所终态并作原生对账，不重复买入。恢复前空档只核对本标的交易历史，不声称持续监控。')
    save(receipt)
    credentials = load_credentials()
    require(set(credentials) == set(NAMES), 'missing_testnet_credentials')
    profile = get_profile('binance_spot_testnet')
    for name in list(os.environ):
        if name.startswith(('BINANCE_', 'QUANT1_BINANCE_')) or name.upper() in {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'}:
            os.environ.pop(name, None)
    bundle = build_node_config(profile, {'api_key': credentials[NAMES[0]], 'api_secret': credentials[NAMES[1]]},
        instrument_ids=['BTCUSDT.BINANCE'], trader_id='ACCEPT-001', max_order_notional=20)
    class TrackedFactory(SpotTestnetHmacExecFactory):
        client = None
        @staticmethod
        def create(*args, **kwargs):
            TrackedFactory.client = SpotTestnetHmacExecFactory.create(*args, **kwargs)
            return TrackedFactory.client
    bundle = dc_replace(bundle, config=replace(bundle.config,
        logging=LoggingConfig(log_level='ERROR', print_config=False), timeout_connection=60.,
        timeout_reconciliation=30., timeout_portfolio=30., timeout_disconnection=5., timeout_post_stop=1.),
        exec_factories={'BINANCE': TrackedFactory})
    http = ReadOnlyTestnet(credentials)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    # Transport task exceptions may carry signed URLs. Persist only safe stage codes.
    loop.set_exception_handler(lambda _loop, context: receipt.setdefault('background_error_types', []).append(type(context.get('exception')).__name__))
    node = assemble_trading_node(bundle, loop=loop)
    iid, venue = InstrumentId.from_str('BTCUSDT.BINANCE'), Venue('BINANCE')
    run_tag = uuid.uuid4().hex[:10]

    class Acceptance(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig(order_id_tag=run_tag))
            self.quote = None
            self.owned = {}
            self.seen_trades = set()
            self.quote_seen = 0.

        def on_start(self):
            self.subscribe_quote_ticks(iid)

        def on_quote_tick(self, tick):
            self.quote, self.quote_seen = tick, time.monotonic()

        def on_order_event(self, event):
            cid = str(event.client_order_id)
            if cid not in self.owned:
                return
            label = self.owned[cid][0]
            receipt['lifecycle'].append({'order': label, 'event': type(event).__name__, 'ts_event': event.ts_event})
            if isinstance(event, OrderFilled) and str(event.trade_id) not in self.seen_trades:
                self.seen_trades.add(str(event.trade_id))
                receipt['fills'].append({'order': label, 'side': event.order_side.name,
                    'quantity': str(event.last_qty), 'price': str(event.last_px),
                    'fee': str(event.commission.as_decimal()), 'fee_currency': str(event.commission.currency),
                    'ts_event': event.ts_event})
            save(receipt)

    strategy = Acceptance()
    node.trader.add_strategy(strategy)

    def fresh_quote():
        require(strategy.quote is not None and time.monotonic()-strategy.quote_seen < 3, 'stale_native_quote')
        q = strategy.quote
        require(0 < q.bid_price.as_decimal() <= q.ask_price.as_decimal(), 'invalid_native_quote')
        return q.bid_price.as_decimal(), q.ask_price.as_decimal()

    async def submit(label, order):
        bid, ask = fresh_quote()
        quantity = order.quantity.as_decimal()
        estimated = quantity if order.is_quote_quantity else quantity * (order.price.as_decimal() if order.order_type.name == 'LIMIT' else ask)
        require(0 < estimated <= CAP and len(receipt['orders']) < 3, 'submission_budget')
        require(node.is_running(), 'node_not_running')
        strategy.owned[str(order.client_order_id)] = (label, order)
        row = {'label': label, 'type': order.order_type.name, 'side': order.side.name,
            'quantity': str(order.quantity), 'quote_quantity': order.is_quote_quantity,
            'estimated_notional': str(estimated), 'state': 'attempt_recorded'}
        receipt['orders'].append(row)
        save(receipt)  # durable before mutation; unknown outcomes never resubmitted
        strategy.submit_order(order)
        await wait_for(lambda: order.status.name not in {'INITIALIZED','SUBMITTED'}, 15, label)
        row['state'] = order.status.name
        save(receipt)
        return row

    async def reconcile(initial, final=False):
        account = await http.read('/api/v3/account')
        actual, delta = balance_map(account), expected_deltas(receipt['fills'])
        mismatches = {}
        # Any change to unrelated assets also fails closed.
        for asset in set(initial) | set(actual) | set(delta):
            difference = actual.get(asset, D(0))-initial.get(asset, D(0))-delta.get(asset, D(0))
            if abs(difference) > D('0.00000001'):
                mismatches[asset] = str(difference)
        receipt['checks']['rest_balance_reconciled'] = not mismatches
        receipt['balance_deltas'] = {a: str(v) for a, v in delta.items()}
        if mismatches:
            receipt['balance_mismatch'] = mismatches
        require(not mismatches, 'external_balance_mismatch')
        native = strategy.portfolio.account(venue)
        require(native is not None, 'native_account_missing')
        def matches():
            return all(abs((native.balance_total(c).as_decimal() if native.balance_total(c) else D(0))-actual.get(str(c),D(0))) <= D('0.00000001') for c in (BTC,USDT))
        await wait_for(matches, 8, 'native_balance_update')
        receipt['checks']['native_balance_reconciled'] = True
        if final:
            receipt['remaining_test_inventory_btc'] = str(delta.get('BTC',D(0)))
        save(receipt)

    async def operate():
        task = None
        initial = None
        try:
            receipt['stage'] = 'preflight_readonly'
            stamp = await http.read('/api/v3/time')
            http.clock = (int(stamp['serverTime']), time.monotonic())
            require(abs(int(time.time()*1000)-http.clock[0]) < 1500, 'local_clock_offset')
            # Do not start alongside another workbench external worker.
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:8790/api/environments', timeout=5) as response:
                rows = json.load(response)['environments']
            require(not any(r['mode'] in {'testnet','small_live','live'} and r['status'] in {'queued','starting','running','stopping'} for r in rows), 'external_worker_active')
            open_orders = await http.read('/api/v3/openOrders')
            require(isinstance(open_orders,list) and not open_orders, 'preexisting_open_orders')
            account = await http.read('/api/v3/account')
            require(account.get('accountType') == 'SPOT' and account.get('canTrade'), 'account_not_trade_ready')
            initial = balance_map(account)
            previous_remote = []
            if resume:
                start = int(dt.datetime.fromisoformat(receipt['started_at']).timestamp()*1000)
                previous_remote = await http.read('/api/v3/allOrders', {'symbol':'BTCUSDT','startTime':start,'limit':100})
                require(len(previous_remote)==2 and all(x['clientOrderId'].startswith('Q1A-') for x in previous_remote), 'unexpected_orders_since_prior_run')
                limit, buy = previous_remote
                require(limit['status']=='CANCELED' and buy['status']=='FILLED' and buy['side']=='BUY', 'prior_remote_state_not_safe')
                trades = await http.read('/api/v3/myTrades', {'symbol':'BTCUSDT','startTime':start,'limit':100})
                expected = sorted((D(f['quantity']),D(f['price']),D(f['fee']),f['fee_currency']) for f in receipt['fills'])
                observed = sorted((D(t['qty']),D(t['price']),D(t['commission']),t['commissionAsset']) for t in trades)
                require(expected==observed and expected, 'prior_trade_history_mismatch')
                for asset, delta in expected_deltas(receipt['fills']).items():
                    initial[asset] = initial.get(asset,D(0))-delta
                receipt['checks']['prior_fills_independently_verified'] = True
            require(next(D(b['free']) for b in account['balances'] if b['asset']=='USDT') >= 40, 'insufficient_test_balance')
            info = await http.read('/api/v3/exchangeInfo', {'symbol':'BTCUSDT'})
            symbol = info['symbols'][0]
            require(symbol['symbol']=='BTCUSDT' and symbol['status']=='TRADING' and symbol.get('quoteOrderQtyMarketAllowed'), 'symbol_not_ready')
            filters = {f['filterType']:f for f in symbol['filters']}
            depth = await http.read('/api/v3/depth', {'symbol':'BTCUSDT','limit':5})
            bid, ask = D(depth['bids'][0][0]), D(depth['asks'][0][0])
            receipt['testnet_book_observation'] = {'bid':str(bid), 'ask':str(ask), 'spread_bps':str((ask-bid)/((bid+ask)/2)*10000),
                'bid_depth_5_usdt':str(sum(D(p)*D(q) for p,q in depth['bids'])),
                'ask_depth_5_usdt':str(sum(D(p)*D(q) for p,q in depth['asks'])), 'mainnet_comparison':'not_measured'}
            receipt['checks']['startup_open_orders_zero'] = True
            receipt['stage'] = 'native_connect'
            save(receipt)
            node.build()
            task = asyncio.create_task(node.run_async())
            receipt['native_node_started'] = True
            await wait_for(lambda: node.kernel.data_engine.check_connected() and node.kernel.exec_engine.check_connected(), 55, 'native_clients')
            # Restored open positions need a mark before kernel portfolio initialization.
            # Subscribe through the registered native actor before waiting for on_start.
            strategy.subscribe_quote_ticks(iid)
            await wait_for(lambda: strategy.is_running and strategy.quote is not None, 75, 'native_connect')
            receipt['checks']['native_quote_and_account_stream'] = True
            await reconcile(initial)
            instrument = node.cache.instrument(iid)
            require(instrument is not None, 'native_instrument_missing')
            if resume:
                from nautilus_trader.execution.messages import GenerateOrderStatusReport
                from nautilus_trader.core.uuid import UUID4
                for old_order in previous_remote:
                    cid = ClientOrderId(old_order['clientOrderId'])
                    report = await TrackedFactory.client.generate_order_status_report(GenerateOrderStatusReport(iid,cid,None,UUID4(),time.time_ns()))
                    require(report is not None and report.order_status.name == old_order['status'], 'native_recovery_report_mismatch')
                    require(node.kernel.exec_engine.reconcile_execution_report(report), 'native_recovery_reconcile_failed')
                    cached = node.cache.order(cid)
                    require(cached is not None and cached.status.name == old_order['status'], 'native_recovery_terminal_missing')
                receipt['checks']['prior_native_terminal_recovered'] = True
                receipt['orders'][1]['recovered_state'] = 'FILLED'
                save(receipt)
            else:
                bid, ask = fresh_quote()
                price, quantity = resting_plan(bid, filters)
                receipt['stage'] = 'resting_limit'
                order = strategy.order_factory.limit(iid, OrderSide.BUY, instrument.make_qty(quantity), instrument.make_price(price),
                    post_only=True, client_order_id=ClientOrderId('Q1A-'+run_tag+'-L'))
                row = await submit('resting_limit', order)
                require(order.status.name == 'ACCEPTED' and not receipt['fills'], 'limit_not_resting')
                remote = await http.read('/api/v3/order', {'symbol':'BTCUSDT','origClientOrderId':str(order.client_order_id)})
                require(remote['status']=='NEW' and D(remote['executedQty'])==0, 'limit_remote_not_resting')
                strategy.cancel_order(order)
                await wait_for(lambda: order.is_closed, 15, 'limit_cancel')
                require(order.status.name == 'CANCELED', 'limit_cancel_not_confirmed')
                row['state'] = 'CANCELED'
                receipt['checks']['native_limit_cancel_lifecycle'] = True
                await reconcile(initial)
                receipt['stage'] = 'market_buy'
                bid, ask = fresh_quote()
                buy_quantity = floor_step(TARGET / ask, D(filters['LOT_SIZE']['stepSize']))
                order = strategy.order_factory.market(iid, OrderSide.BUY, instrument.make_qty(buy_quantity),
                    client_order_id=ClientOrderId('Q1A-'+run_tag+'-B'))
                row = await submit('market_buy', order)
                await wait_for(lambda: order.is_closed, 15, 'market_buy_fill')
                require(order.status.name=='FILLED' and any(f['order']=='market_buy' for f in receipt['fills']), 'buy_fill_missing')
                row['state'] = 'FILLED'
                await reconcile(initial)
            net_btc = expected_deltas(receipt['fills'])['BTC']
            step = D(filters['LOT_SIZE']['stepSize'])
            quantity = floor_step(net_btc, step)
            bid, ask = fresh_quote()
            minimum = D(filters.get('NOTIONAL',filters.get('MIN_NOTIONAL',{})).get('minNotional','0'))
            require(quantity>0 and minimum <= quantity*bid and quantity*ask <= CAP, 'sell_size_not_feasible')
            receipt['stage'] = 'market_sell_acquired_only'
            order = strategy.order_factory.market(iid, OrderSide.SELL, instrument.make_qty(quantity),
                client_order_id=ClientOrderId('Q1A-'+run_tag+'-S'))
            row = await submit('market_sell', order)
            await wait_for(lambda: order.is_closed, 15, 'market_sell_fill')
            require(order.status.name=='FILLED', 'sell_fill_missing')
            row['state'] = 'FILLED'
            await reconcile(initial, final=True)
            receipt['stage'] = 'independent_trade_check'
            for cid,(label,order) in strategy.owned.items():
                remote = await http.read('/api/v3/order', {'symbol':'BTCUSDT','origClientOrderId':cid})
                require(remote['status']==order.status.name, 'remote_order_state_mismatch')
                if label != 'resting_limit':
                    trades = await http.read('/api/v3/myTrades', {'symbol':'BTCUSDT','orderId':remote['orderId']})
                    native_fills = [f for f in receipt['fills'] if f['order']==label]
                    expected = sorted((D(f['quantity']),D(f['price']),D(f['fee']),f['fee_currency']) for f in native_fills)
                    observed = sorted((D(t['qty']),D(t['price']),D(t['commission']),t['commissionAsset']) for t in trades)
                    require(expected==observed and expected, 'trade_fee_crosscheck_failed')
            receipt['checks']['exchange_trades_fees_match_native'] = True
            receipt['checks']['market_fill_lifecycle'] = True
            receipt['checks']['actual_commission_nonzero'] = any(D(f['fee'])!=0 for f in receipt['fills'])
            require(not await http.read('/api/v3/openOrders'), 'remaining_open_orders')
            receipt['checks']['final_open_orders_zero'] = True
            receipt['passed'], receipt['status'] = True, 'passed'
            receipt['cleanup_attention_required'] = False
        except Exception as exc:
            client = TrackedFactory.client
            receipt['connection_diagnostics'] = {'node_running':node.is_running(), 'exec_connected':node.kernel.exec_engine.check_connected(), 'data_connected':node.kernel.data_engine.check_connected(), 'signed_stream_authenticated':bool(client and client._ws_client.is_authenticated), 'native_quote_seen':strategy.quote is not None, 'strategy_running':strategy.is_running, 'portfolio_initialized':node.kernel.portfolio.initialized, 'connect_failure':getattr(client,'_quant1_connect_failure',None)}
            receipt['status'] = 'failed'
            receipt['failure'] = str(exc) if isinstance(exc,GuardError) else type(exc).__name__
        finally:
            # Cancel only this run's known, currently open orders through the node.
            for cid,(label,order) in strategy.owned.items():
                if order.is_open and not order.is_pending_cancel:
                    try:
                        strategy.cancel_order(order)
                        await wait_for(lambda: order.is_closed, 10, 'cleanup_cancel')
                    except Exception:
                        receipt['cleanup_attention_required'] = True
            if initial is not None:
                try:
                    orders = await http.read('/api/v3/openOrders')
                    receipt['final_open_order_count'] = len(orders)
                    if orders:
                        receipt['passed'] = False
                        receipt['cleanup_attention_required'] = True
                    await reconcile(initial, final=True)
                except Exception:
                    receipt['passed'] = False
                    receipt['final_reconciliation_failed'] = True
            if task is not None:
                try:
                    await asyncio.wait_for(node.stop_async(), timeout=15)
                except Exception:
                    receipt['shutdown_attention_required'] = True
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            receipt['status'] = 'passed' if receipt['passed'] else 'failed'
            receipt['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
            save(receipt)

    try:
        loop.run_until_complete(operate())
    finally:
        # Dispose may close a supplied event loop in this pinned version.
        remaining = asyncio.all_tasks(loop)
        for task in remaining:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*remaining, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_default_executor())
        node.dispose()
        if not loop.is_closed():
            loop.close()
        credentials.clear()
    return 0 if receipt['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute-testnet', action='store_true')
    parser.add_argument('--resume-acquired-only', action='store_true', help='Only after independent reconciliation of the exact two-order prior run; one remaining sell, never a new buy')
    args = parser.parse_args()
    if not args.execute_testnet:
        print('No action: explicit --execute-testnet required after bounded user consent.')
        return 2
    # Native live kernels require logging; discard process-level raw transport logs.
    # Sanitized progress/events are independently written to the receipt.
    null_fd = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null_fd, 1)
    os.dup2(null_fd, 2)
    os.close(null_fd)
    LOCK.parent.mkdir(exist_ok=True)
    # Exclusive latch; never steal a lock based on PID heuristics.
    try:
        handle = LOCK.open('x', encoding='utf-8')
    except FileExistsError:
        print('Acceptance locked; inspect the existing run, do not retry orders.')
        return 2
    try:
        with handle:
            handle.write(str(os.getpid()))
        return run(resume=args.resume_acquired_only)
    except Exception as exc:
        import traceback
        if RECEIPT.exists():
            receipt = json.loads(RECEIPT.read_text(encoding='utf-8'))
            if not receipt.get('passed'):
                receipt.update(status='failed', passed=False, failure_type=type(exc).__name__, failure_frames=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(exc.__traceback__)])
                save(receipt)
        print('Acceptance stopped safely; error type: ' + type(exc).__name__)
        return 1
    finally:
        LOCK.unlink(missing_ok=True)
        print('Redacted receipt: ' + str(RECEIPT))


if __name__ == '__main__':
    raise SystemExit(main())
