import asyncio
from decimal import Decimal as D
import hashlib
import hmac
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accept_spot_testnet_native as a
from apps.api.spot_testnet_stream import SpotTestnetHmacStream, validate_config
from apps.api.venue_profiles import build_node_config
from msgspec.structs import replace
from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment


class GuardTests(unittest.TestCase):
    def test_limit_step_and_budget(self):
        filters={'PRICE_FILTER':{'tickSize':'.01'}, 'LOT_SIZE':{'stepSize':'.00001'},'NOTIONAL':{'minNotional':'5'}}
        price, qty=a.resting_plan(D('95000.12'),filters)
        self.assertLess(price,D('95000.12'))
        self.assertLessEqual(price*qty,D(15))
        self.assertGreater(price*qty,D(5))
        self.assertEqual(qty% D('.00001'),0)

    def test_minimum_too_high_rejected(self):
        filters={'PRICE_FILTER':{'tickSize':'.01'}, 'LOT_SIZE':{'stepSize':'.00001'},'NOTIONAL':{'minNotional':'25'}}
        with self.assertRaises(a.GuardError): a.resting_plan(D('95000'),filters)

    def test_fee_currency_and_acquired_only(self):
        fills=[{'side':'BUY','quantity':'.0002','price':'75000','fee':'.0000002','fee_currency':'BTC'}]
        delta=a.expected_deltas(fills)
        self.assertEqual(delta['BTC'],D('.0001998'))
        sell=a.floor_step(delta['BTC'],D('.00001'))
        self.assertEqual(sell,D('.00019'))
        fills.append({'side':'SELL','quantity':str(sell),'price':'74990','fee':'.0142481','fee_currency':'USDT'})
        self.assertEqual(a.expected_deltas(fills)['BTC'],D('.0000098'))
        self.assertEqual(a.expected_deltas(fills)['USDT'], D('-0.7661481'))

    def test_third_currency_fee(self):
        delta=a.expected_deltas([{'side':'BUY','quantity':'.0002','price':'75000','fee':'.001','fee_currency':'BNB'}])
        self.assertEqual(delta['BNB'],D('-.001'))

    def test_readonly_paths(self):
        http=a.ReadOnlyTestnet({})
        for path in ['/api/v3/order/test','https://api.binance.com/api/v3/account','/sapi/v1/account']:
            with self.assertRaises(a.GuardError): http.get(path)

    def test_profile_guard(self):
        bundle=build_node_config('binance_spot_testnet',{'api_key':'fake','api_secret':'fake'},instrument_ids=['BTCUSDT.BINANCE'],max_order_notional=20)
        config=bundle.config.exec_clients['BINANCE']
        validate_config(config)
        for overrides in [{'environment':BinanceEnvironment.LIVE},{'base_url_http':'https://api.binance.com'}, {'max_retries':1},{'proxy_url':'http://localhost:1234'}]:
            with self.assertRaises(ValueError): validate_config(replace(config,**overrides))


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def stream(self):
        # Isolated protocol object: no sockets or native logger, fake credentials.
        obj=object.__new__(SpotTestnetHmacStream)
        obj._base_url='wss://ws-api.testnet.binance.vision/ws-api/v3'
        obj._is_futures=False; obj._ed25519_key=None; obj._hmac_secret='fake-secret'
        obj._api_key='fake-key'; obj._clock=Mock(); obj._clock.timestamp_ms.return_value=123456
        obj._is_authenticated=False; obj._dispatch_buffer=[]; obj._dispatch_paused=False
        obj._send_request=AsyncMock(return_value={'result':{'subscriptionId':0}})
        return obj

    async def test_hmac_subscription_without_false_login(self):
        obj=self.stream()
        await obj.session_logon()
        self.assertFalse(obj._is_authenticated)
        obj._send_request.assert_not_awaited()
        self.assertEqual(await obj.subscribe_user_data_stream(),'0')
        method,params=obj._send_request.call_args.args
        self.assertEqual(method,'userDataStream.subscribe.signature')
        self.assertEqual(params['signature'],hmac.new(b'fake-secret',b'apiKey=fake-key&timestamp=123456',hashlib.sha256).hexdigest())
        self.assertTrue(obj._is_authenticated)

    async def test_subscription_failure_does_not_mark_ready(self):
        obj=self.stream(); obj._send_request.return_value={'result':{}}
        with self.assertRaises(RuntimeError): await obj.subscribe_user_data_stream()
        self.assertFalse(obj._is_authenticated)
        self.assertFalse(obj._dispatch_paused)

    async def test_recovery_hook_order(self):
        obj=self.stream(); marks=[]
        async def hook(): marks.append((obj._is_authenticated,obj._dispatch_paused))
        obj._safe_pre_dispatch_hook=hook_wrapper=AsyncMock(side_effect=lambda fn: fn())
        # AsyncMock does not await nested coroutine side effects; use explicit await.
        async def wrapper(fn): await fn()
        obj._safe_pre_dispatch_hook=wrapper
        await obj.subscribe_user_data_stream(hook)
        self.assertEqual(marks,[(True,True)])
        self.assertFalse(obj._dispatch_paused)

if __name__=='__main__': unittest.main()
