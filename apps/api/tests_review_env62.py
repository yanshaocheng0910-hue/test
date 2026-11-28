"""Independent, isolated §6.2 review. No venue client build/connect/run or real data writes."""
from __future__ import annotations

import asyncio
from decimal import Decimal
import importlib.util
import json
import os
import socket
import unittest
from unittest.mock import patch

from apps.api.venue_profiles import (
    NativeNodeBundle, VenueConfigurationError, assemble_trading_node,
    build_node_config, get_profile, list_profiles, preflight_profile,
)


class VenueProfileReview(unittest.TestCase):
    def test_catalog_is_public_metadata_and_per_profile_scope(self):
        rows = list_profiles()
        self.assertEqual(len(rows), 16)
        self.assertEqual(len({row['id'] for row in rows}), len(rows))
        names = [name for row in rows for name in row['credential_env_names'].values()]
        self.assertEqual(len(set(names)), len(names))
        for row in rows:
            self.assertFalse(row['account_verified'])
            self.assertEqual(row['external_validation'], 'not_performed')
            self.assertTrue(all(x.startswith(('https://', 'wss://')) for x in row['endpoints'].values()))
            self.assertTrue(all(x.startswith('QUANT1_') for x in row['credential_env_names'].values()))
        rows[0]['endpoints']['http'] = 'https://invalid.example'
        self.assertNotEqual(list_profiles()[0]['endpoints']['http'], 'https://invalid.example')

    def test_environment_endpoint_and_product_isolation(self):
        spot = get_profile('binance_spot_testnet')
        demo = get_profile('binance_spot_demo')
        live = get_profile('binance_spot_live')
        self.assertEqual(spot['endpoints']['http'], 'https://testnet.binance.vision')
        self.assertEqual(demo['endpoints']['http'], 'https://demo-api.binance.com')
        self.assertEqual(live['endpoints']['http'], 'https://api.binance.com')
        futures = get_profile('binance_usdt_futures_live')
        self.assertEqual(futures['endpoints']['execution_stream_ws'], 'wss://fstream.binance.com/private')
        self.assertNotEqual(futures['endpoints']['data_ws'], futures['endpoints']['execution_stream_ws'])
        small = get_profile('binance_spot_small_live')
        self.assertEqual(small['endpoints'], live['endpoints'])
        self.assertNotEqual(small['account_product_scope'], live['account_product_scope'])
        self.assertNotEqual(small['credential_env_names'], live['credential_env_names'])
        self.assertIn('testnet', get_profile('hyperliquid_perp_testnet')['endpoints']['info_http'])

    def test_unsupported_combinations_are_not_silent_fallbacks(self):
        for name in ('polymarket_outcome_testnet', 'polymarket_outcome_demo', 'hyperliquid_perp_demo',
                     'binance_coin_futures_testnet', 'binance_margin_live', 'binance_spot_paper'):
            with self.subTest(name=name), self.assertRaises(VenueConfigurationError):
                build_node_config(name)
        for mode in ('paper', 'fast_backtest', 'event_replay', 'live'):
            with self.subTest(mode=mode), self.assertRaises(VenueConfigurationError):
                preflight_profile('binance_spot_testnet', mode)

    def test_all_available_profiles_use_actual_native_config_and_factories(self):
        from nautilus_trader.config import TradingNodeConfig
        from nautilus_trader.live.factories import LiveDataClientFactory, LiveExecClientFactory
        for profile in list_profiles():
            preflight = preflight_profile(profile['id'], profile['mode'])
            self.assertEqual(preflight['ready_scope'], 'local_native_configuration_only')
            self.assertFalse(preflight['operational_ready'])
            if not preflight['ready']:
                with self.assertRaises(VenueConfigurationError):
                    build_node_config(profile)
                continue
            with self.subTest(profile=profile['id']):
                bundle = build_node_config(profile)
                self.assertIsInstance(bundle.config, TradingNodeConfig)
                self.assertFalse(bundle.config.risk_engine.bypass)
                self.assertEqual(len(bundle.config.data_clients), 1)
                self.assertEqual(len(bundle.config.exec_clients), 1)
                self.assertTrue(all(issubclass(x, LiveDataClientFactory) for x in bundle.data_factories.values()))
                self.assertTrue(all(issubclass(x, LiveExecClientFactory) for x in bundle.exec_factories.values()))
                execution = next(iter(bundle.config.exec_clients.values()))
                if profile['venue'] != 'polymarket':
                    self.assertEqual(execution.environment.name.upper(), profile['native_environment'])
                if profile['venue'] == 'hyperliquid':
                    self.assertEqual(len(execution.product_types), 1)
                    self.assertEqual(execution.product_types[0].value, profile['product'])

    def test_missing_optional_dependency_is_explicit_not_mock(self):
        with patch('apps.api.venue_profiles.importlib.util.find_spec', return_value=None):
            result = preflight_profile('polymarket_outcome_live', 'live')
            self.assertFalse(result['ready'])
            self.assertTrue(any(item['name'] == 'optional_dependency' and not item['passed'] for item in result['checks']))
            with self.assertRaises(VenueConfigurationError):
                build_node_config('polymarket_outcome_live')

    def test_preflight_and_config_do_not_read_credential_values(self):
        # Warm import dependencies before checking this module's runtime behavior.
        build_node_config('binance_spot_testnet')
        build_node_config('hyperliquid_perp_testnet')
        with patch.dict(os.environ, {'QUANT1_BINANCE_SPOT_TESTNET_API_KEY': 'must-never-be-read'}):
            with patch('os.getenv', side_effect=AssertionError('Unexpected environment lookup')):
                rows = list_profiles()
                result = preflight_profile('binance_spot_testnet', 'testnet')
                first = build_node_config('binance_spot_testnet')
                second = build_node_config('hyperliquid_perp_testnet')
                self.assertIsNone(first.config.exec_clients['BINANCE'].api_key)
                self.assertIsNone(second.config.exec_clients['HYPERLIQUID'].private_key)
                self.assertNotIn('must-never-be-read', json.dumps([rows, result]))

    def test_explicit_secrets_are_not_env_names_or_repr(self):
        sentinel = 'review-only-no-real-secret'
        bundle = build_node_config('binance_spot_testnet', {'api_key': sentinel, 'api_secret': sentinel})
        self.assertTrue(bundle.credentials_supplied)
        self.assertEqual(bundle.config.exec_clients['BINANCE'].api_key, sentinel)
        self.assertIsNone(bundle.config.data_clients['BINANCE'].api_key)
        self.assertNotIn(sentinel, repr(bundle))
        for credentials in ({}, {'api_key': sentinel}, {'api_key': '', 'api_secret': sentinel},
                            {'api_key': sentinel, 'api_secret': sentinel, 'base_url_http': 'http://bad'}):
            with self.subTest(fields=list(credentials)), self.assertRaises(VenueConfigurationError):
                build_node_config('binance_spot_testnet', credentials)

    def test_client_overrides_cannot_replace_fixed_endpoint(self):
        malicious = get_profile('binance_spot_testnet')
        malicious['endpoints']['http'] = 'http://127.0.0.1:1'
        malicious['native_environment'] = 'LIVE'
        bundle = build_node_config(malicious)
        client = bundle.config.exec_clients['BINANCE']
        self.assertEqual(client.base_url_http, 'https://testnet.binance.vision')
        self.assertEqual(client.environment.name, 'TESTNET')

    def test_instrument_and_notional_native_binding(self):
        bundle = build_node_config('binance_spot_testnet', instrument_ids=['BTCUSDT.BINANCE'], max_order_notional='25.75')
        self.assertEqual(bundle.config.risk_engine.max_notional_per_order, {'BTCUSDT.BINANCE': 25})
        client = bundle.config.exec_clients['BINANCE']
        self.assertFalse(client.instrument_provider.load_all)
        self.assertEqual({str(x) for x in client.instrument_provider.load_ids}, {'BTCUSDT.BINANCE'})
        for ids in (['BTCUSDT-PERP.BINANCE'], ['BTC-USD-PERP.HYPERLIQUID']):
            with self.subTest(ids=ids), self.assertRaises(VenueConfigurationError):
                build_node_config('binance_spot_live', instrument_ids=ids)
        for amount in ('NaN', 'Infinity', '0', '-1', True):
            with self.subTest(amount=amount), self.assertRaises(VenueConfigurationError):
                build_node_config('binance_spot_testnet', instrument_ids=['BTCUSDT.BINANCE'], max_order_notional=amount)
        with self.assertRaises(VenueConfigurationError):
            build_node_config('binance_spot_testnet', max_order_notional='25')

    def test_real_native_node_registered_but_never_built_or_connected(self):
        from nautilus_trader.live.node import TradingNode
        bundle = build_node_config('binance_spot_testnet', instrument_ids=['BTCUSDT.BINANCE'])
        loop = asyncio.new_event_loop()
        node = None
        try:
            with patch.object(TradingNode, 'build', side_effect=AssertionError('No client build in review')):
                with patch.object(TradingNode, 'run', side_effect=AssertionError('No live run in review')):
                    with patch.object(socket.socket, 'connect', side_effect=AssertionError('No external connection')):
                        node = assemble_trading_node(bundle, loop=loop)
                        self.assertIsInstance(node, TradingNode)
                        self.assertFalse(node.is_built())
                        self.assertFalse(node.is_running())
        finally:
            if node is not None:
                node.dispose()
            if not loop.is_closed():
                loop.close()



class ExternalPolicyReview(unittest.TestCase):
    def config(self, mode='live', skip=False):
        from apps.api.environments import EnvironmentConfig
        return EnvironmentConfig(name='isolated-review',mode=mode,venue_profile_id='binance_spot_'+mode,
            skip_validation=skip,run={'capital':100,'max_order_notional':100,'max_position_notional':100,
                                     'max_drawdown_limit_pct':10,'daily_loss_limit':10})

    def auth(self):
        return {'enabled':True,'authorized_modes':['testnet','small_live','live'],
                'account_ref':'isolated-not-an-account','dedicated_account_confirmed':True,
                'instrument_ids':['BTCUSDT.BINANCE'],'approved_instruments':['BTCUSDT.BINANCE'],
                'limits':{'capital_cap':150,'max_order_notional':100,'max_position_notional':100,
                          'max_drawdown_limit_pct':10,'daily_loss_limit':10}}

    def test_skipping_validation_is_warning_not_live_gate(self):
        from apps.api.environments import preflight
        config = self.config()
        profile = get_profile(config.venue_profile_id)
        env = {name:'isolated-not-valid-credentials' for name in profile['credential_env_names'].values()}
        with patch.dict(os.environ,env,clear=True), patch('apps.api.environments.authorizations',return_value={profile['id']:self.auth()}):
            for skip in (False,True):
                config.skip_validation=skip
                result=preflight(config)
                self.assertTrue(result['ready'],result['checks'])
                self.assertEqual(next(c for c in result['checks'] if c['id']=='prior_validation')['status'],'warning')

    def test_skipping_does_not_override_asset_authorization_or_risk(self):
        from apps.api.environments import preflight
        config=self.config(skip=True);profile=get_profile(config.venue_profile_id)
        env={name:'isolated-not-valid-credentials' for name in profile['credential_env_names'].values()}
        bad = [dict(self.auth(),approved_instruments=[]),dict(self.auth(),enabled=False),
               dict(self.auth(),dedicated_account_confirmed=False),dict(self.auth(),account_ref='')]
        for authorization in bad:
            with self.subTest(auth=list(authorization)),patch.dict(os.environ,env,clear=True),patch('apps.api.environments.authorizations',return_value={profile['id']:authorization}):
                self.assertFalse(preflight(config)['ready'])
        with patch.dict(os.environ,{},clear=True),patch('apps.api.environments.authorizations',return_value={profile['id']:self.auth()}):
            self.assertFalse(preflight(config)['ready'])

    def test_same_account_cross_profile_is_mutually_exclusive(self):
        from apps.api.environments import EnvironmentManager
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as temporary:
            manager=EnvironmentManager(Path(temporary))
            auth={name:self.auth() for name in ['binance_spot_small_live','binance_spot_live']}
            first=manager.create(self.config('small_live'))
            second=manager.create(self.config('live'))
            ready={'ready':True,'dataset_snapshot':None,'checks':[],'warnings':[]}
            with patch('apps.api.environments.preflight',return_value=ready),patch('apps.api.environments.authorizations',return_value=auth),patch('threading.Thread.start') as start:
                with self.assertRaises(ValueError):
                    manager.start(first['id'],confirmation=None)
                manager.start(first['id'],confirmation='启动真实交易:'+first['id'])
                self.assertEqual(start.call_count,1)
                manager.workers[first['id']]=Mock(is_alive=Mock(return_value=True))
                with self.assertRaises(ValueError):
                    manager.start(second['id'],confirmation='启动真实交易:'+second['id'])
                self.assertEqual(start.call_count,1)

    def test_worker_requires_confirmed_exact_scope_before_any_node(self):
        from apps.api.venue_worker import checked_authorization
        identifier='67b57e13-8f35-49a2-bbcf-f9dfcfdc11a8'
        envelope={'environment_id':identifier,'config':self.config().model_dump(mode='json'),'authorization_snapshot':self.auth(),'account_ref':self.auth()['account_ref']}
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(ValueError): checked_authorization(envelope)
        with patch.dict(os.environ,{'QUANT1_USER_CONFIRMED_ENVIRONMENT':identifier},clear=True):
            with patch('apps.api.venue_worker.preflight',return_value={'ready':True}),patch('apps.api.venue_worker.authorizations',return_value={'binance_spot_live':self.auth()}):
                config,profile,auth=checked_authorization(envelope)
                self.assertEqual(profile['product'],'spot')
                envelope['config']['run']['initial_btc']=0.1
                with self.assertRaises(ValueError):checked_authorization(envelope)
                envelope['config']['run']['initial_btc']=0
                envelope['config']['venue_profile_id']='hyperliquid_spot_live'
                with self.assertRaises(ValueError):checked_authorization(envelope)

    def test_actual_low_balance_cap_not_form_capital(self):
        from apps.api.venue_worker import verify_balance_cap
        config=self.config('small_live')
        self.assertEqual(verify_balance_cap(config,self.auth(),100,0,100),Decimal(100))
        with self.assertRaises(ValueError):verify_balance_cap(config,self.auth(),151,0,100)
        with self.assertRaises(ValueError):verify_balance_cap(config,self.auth(),100,1,100)
        with self.assertRaises(ValueError):verify_balance_cap(config,self.auth(),0,2,100)

    def test_credentials_are_explicitly_profile_scoped(self):
        from apps.api.venue_worker import explicit_credentials
        profile=get_profile('binance_spot_testnet')
        with self.assertRaises(ValueError):
            explicit_credentials(profile,{'BINANCE_API_KEY':'ambient-must-not-fallback','BINANCE_API_SECRET':'ambient'})
        env={name:'mock-value' for name in profile['credential_env_names'].values()}
        self.assertEqual(explicit_credentials(profile,env),{'api_key':'mock-value','api_secret':'mock-value'})

    def test_mock_worker_dispatch_uses_native_boundary_without_network(self):
        from apps.api import venue_worker
        from unittest.mock import Mock
        import tempfile
        from pathlib import Path
        config=self.config('testnet');profile=get_profile(config.venue_profile_id)
        class FakeNode:
            def __init__(self):
                self.trader=Mock();self.build=Mock();self.dispose=Mock()
            async def run_async(self):return None
            async def stop_async(self):return None
        node=FakeNode()
        isolated_loop=asyncio.new_event_loop()
        env={name:'review-only-fake' for name in profile['credential_env_names'].values()}
        with tempfile.TemporaryDirectory() as temporary,patch.dict(os.environ,env,clear=True):
            envelope={'environment_id':'67b57e13-8f35-49a2-bbcf-f9dfcfdc11a8','progress_path':str(Path(temporary)/'progress.json'),'stop_path':str(Path(temporary)/'stop.json')}
            with patch('apps.api.venue_worker.authorizations',return_value={profile['id']:self.auth()}),patch('apps.api.venue_worker.checked_authorization',return_value=(config,profile,self.auth())),patch('apps.api.venue_worker.assemble_trading_node',return_value=node),patch('apps.api.venue_worker.asyncio.new_event_loop',return_value=isolated_loop),patch.object(socket.socket,'connect',side_effect=AssertionError('no network')):
                with self.assertRaisesRegex(RuntimeError,'意外结束'):
                    venue_worker.execute(envelope)
                node.build.assert_called_once()
                node.trader.add_strategy.assert_called_once()
                node.dispose.assert_called_once()
                Path(envelope['stop_path']).write_text('{}')
                with self.assertRaisesRegex(ValueError,'未连接'):
                    venue_worker.execute(envelope)
                self.assertEqual(node.build.call_count,1)



class SimulationEnvironmentReview(unittest.TestCase):
    def config(self, **changes):
        from apps.api.common import RunRequest
        values={'fast_period':3,'slow_period':8,'capital':100}
        values.update(changes)
        return RunRequest(**values).model_dump(mode='json')

    def run_event(self, **changes):
        from apps.api.event_runner import run
        from apps.api.event_data import list_event_sources
        return run(self.config(**changes),event_dataset_id=list_event_sources()[0]['id'])

    def test_depth_partial_ioc_cancel_and_exact_cash_replay(self):
        result=self.run_event(capital=10000)
        partial=[o for o in result['orders'] if 0<o['filled_quantity']<o['quantity']]
        self.assertTrue(partial)
        self.assertTrue(all(o['status']=='CANCELED' for o in partial))
        cash,holding=Decimal(10000),Decimal(0)
        for fill in result['fills']:
            q,p,fee=map(lambda k:Decimal(str(fill[k])),['quantity','price','fee'])
            if fill['side']=='BUY':cash-=q*p+fee;holding+=q
            else:cash+=q*p-fee;holding-=q
        self.assertAlmostEqual(float(cash),result['summary']['cash'],places=6)
        self.assertAlmostEqual(float(holding),result['summary']['holding_quantity'],places=6)
        self.assertTrue(result['provenance']['account_reconciled'])
        first=partial[0]
        fills=[f for f in result['fills'] if f['order_id']==first['id']]
        self.assertGreater(len(set(f['price'] for f in fills)),1)

    def test_no_future_research_and_strict_decision_delay(self):
        from copy import deepcopy
        from apps.api.event_data import fixture_document,register_event_dataset
        from apps.api.event_runner import run
        import tempfile
        from pathlib import Path
        import pandas as pd
        baseline=self.run_event()
        for order in baseline['orders']:
            self.assertEqual(pd.Timestamp(order['decision_time']).value,pd.Timestamp(order['available_at']).value+1)
            research={r['id']:r for r in baseline['research_events']}
            for rid in order['research_ids']:
                self.assertLess(pd.Timestamp(research[rid]['available_at']),pd.Timestamp(order['decision_time']))
        document=deepcopy(fixture_document())
        for event in document['events']:
            if event['kind']=='research':
                event['available_at']='2026-08-01T00:05:00+00:00'
                event['received_at']=event['available_at']
        with tempfile.TemporaryDirectory() as temporary,patch('apps.api.event_data.EVENTS_ROOT',Path(temporary)):
            source=register_event_dataset(document)
            delayed=run(self.config(research_min_score=-1),event_dataset_id=source['id'])
            self.assertEqual(delayed['fills'],[])
            self.assertTrue(any('research_unavailable_or_below_threshold' in r['reasons'] for r in delayed['risk_decisions']))
            self.assertEqual(delayed['provenance']['source_kind'],'user_import_unverified')

    def test_failure_and_latency_are_native_lifecycle_results(self):
        import pandas as pd
        rejected=self.run_event(reject_order_every=1)
        self.assertTrue(rejected['orders'])
        self.assertTrue(all(o['status']=='REJECTED' for o in rejected['orders']))
        self.assertEqual(rejected['fills'],[])
        self.assertIn('OrderRejected',{e['type'] for e in rejected['order_events']})
        cancel=self.run_event(order_type='LIMIT',limit_offset_bps=-100,cancel_after_events=1,reject_cancel_every=1)
        self.assertIn('OrderCancelRejected',{e['type'] for e in cancel['order_events']})
        self.assertTrue(any(o['status']=='ACCEPTED' for o in cancel['orders']))
        delayed=self.run_event(order_latency_ms=2500)
        for fill in delayed['fills']:
            self.assertGreaterEqual(pd.Timestamp(fill['time']).value-pd.Timestamp(fill['decision_time']).value,2_500_000_000)

    def test_repeat_and_paper_economic_results_match_without_fake_ids(self):
        from apps.api.event_runner import run
        from apps.api.event_data import list_event_sources
        first=self.run_event();second=self.run_event()
        self.assertEqual(first['summary'],second['summary'])
        self.assertEqual(first['series'],second['series'])
        fields=('quantity','price','fee','side','time','signal_time','decision_time')
        projection=lambda result:[[fill[k] for k in fields] for fill in result['fills']]
        self.assertEqual(projection(first),projection(second))
        paper=run(self.config(),mode='paper',event_dataset_id=list_event_sources()[0]['id'])
        self.assertEqual(paper['summary'],first['summary'])
        self.assertEqual(projection(paper),projection(first))
        self.assertEqual(paper['provenance']['mode'],'paper')
        self.assertFalse(paper['provenance']['live_trading'])
        self.assertTrue(paper['provenance']['is_fixture'])

    def test_stop_publishes_partial_consistent_prefix_not_completed(self):
        from apps.api.event_runner import run
        from apps.api.event_data import list_event_sources
        from apps.api.common import atomic_json
        import tempfile
        from pathlib import Path
        full=self.run_event()
        with tempfile.TemporaryDirectory() as temporary:
            stop=Path(temporary)/'stop.json';progress=Path(temporary)/'progress.json'
            def publish(path,value):
                atomic_json(path,value)
                if value.get('status')=='running' and value.get('cursor',0)>=80:
                    stop.write_text('{}')
            with patch('apps.api.event_runner.atomic_json',side_effect=publish):
                result=run(self.config(),mode='paper',event_dataset_id=list_event_sources()[0]['id'],stop_path=stop,progress_path=progress)
            self.assertEqual(result['execution_status'],'stopped')
            self.assertTrue(result['provenance']['partial'])
            self.assertTrue(result['provenance']['account_reconciled'])
            self.assertLess(len(result['series']),len(full['series']))
            self.assertEqual(result['series'],full['series'][:len(result['series'])])
            self.assertEqual(json.loads(progress.read_text(encoding='utf-8'))['status'],'stopped')

    def test_book_sequence_and_first_available_snapshot_guard(self):
        from apps.api.event_data import fixture_document,validate_document
        from copy import deepcopy
        base=fixture_document()
        # A past trade before the first available snapshot must not use that future snapshot's price.
        extra=deepcopy(next(e for e in base['events'] if e['kind']=='trade'))
        extra['id']='before-first-book'
        for key in ['event_time','available_at','received_at']:extra[key]='2026-07-31T23:59:59Z'
        base['events'].insert(0,extra)
        with self.assertRaises(ValueError):validate_document(base)
        base=fixture_document()
        extra={'id':'gap','kind':'book_delta','event_time':'2026-08-01T00:00:00Z','available_at':'2026-08-01T00:00:00Z',
               'received_at':'2026-08-01T00:00:00Z','source':'review-unverified',
               'payload':{'sequence':3,'side':'BUY','price':99.98,'quantity':0.1}}
        base['events'].insert(1,extra)
        with self.assertRaises(ValueError):validate_document(base)

    def test_shared_risk_remembers_no_trade_high_watermark(self):
        from apps.api.native_models import RiskGate
        from apps.api.common import RunRequest
        gate=RiskGate(RunRequest(max_drawdown_limit_pct=10),1000)
        gate.observe(Decimal(1500),'2026-08-01T00:00:00Z')
        approved=gate.check(intent_id='review-buy',side='BUY',quantity=Decimal(1),price=Decimal(10),
                            cash=Decimal(1200),holding=Decimal(0),timestamp='2026-08-01T01:00:00Z')
        self.assertFalse(approved)
        self.assertIn('max_drawdown_limit',gate.audit[-1]['reasons'])
        sell=gate.check(intent_id='review-sell',side='SELL',quantity=Decimal(1),price=Decimal(10),
                        cash=Decimal(1190),holding=Decimal(1),timestamp='2026-08-01T01:00:00Z')
        self.assertTrue(sell)



class NativeCostReview(unittest.TestCase):
    def run_product(self,product):
        from apps.api.event_runner import run
        from apps.api.common import RunRequest
        from apps.api.event_data import list_event_sources
        source=next(s for s in list_event_sources() if s['product']==product and s['is_fixture'])
        request=RunRequest(fast_period=5,slow_period=12,capital=10000,product=product,
                          funding_mode='event_rate' if product=='perpetual' else 'not_applicable',
                          gas_mode='event_cost' if product=='chain_spot' else 'not_applicable')
        return run(request.model_dump(mode='json'),event_dataset_id=source['id'])

    def test_perpetual_funding_cash_and_unrealized_independently_replayed(self):
        import pandas as pd
        result=self.run_product('perpetual')
        cash,qty,average=Decimal(10000),Decimal(0),Decimal(0)
        ordered=sorted(result['fills'],key=lambda fill:(fill['time'],fill['id']))
        for fill in ordered:
            q,p,fee=map(lambda key:Decimal(str(fill[key])),['quantity','price','fee'])
            if fill['side']=='BUY':
                average=(average*qty+q*p)/(qty+q);qty+=q
            else:
                cash+=q*(p-average);qty-=q
            cash-=fee
        costs=result['cost_events']
        self.assertEqual(len(costs),3)
        self.assertTrue(any(c['amount']<0 for c in costs))
        for cost in costs:
            past=sum((Decimal(str(f['quantity']))*(1 if f['side']=='BUY' else -1)
                      for f in ordered if pd.Timestamp(f['time'])<pd.Timestamp(cost['available_at'])),Decimal(0))
            self.assertAlmostEqual(float(past),cost['position_quantity'],places=6)
            expected=past*Decimal(str(cost['mark_price']))*Decimal(str(cost['rate']))
            self.assertAlmostEqual(float(expected),cost['amount'],places=7)
            self.assertAlmostEqual(cost['balance_after']-cost['balance_before'],cost['account_delta'],places=7)
            self.assertAlmostEqual(cost['account_delta'],-cost['amount'],places=7)
            self.assertTrue(cost['native_account_adjusted'])
            cash+=Decimal(str(cost['account_delta']))
        unrealized=qty*(Decimal(str(result['summary']['last_price']))-average)
        self.assertAlmostEqual(float(cash),result['summary']['cash'],places=5)
        self.assertAlmostEqual(float(unrealized),result['summary']['unrealized_pnl'],places=5)
        self.assertAlmostEqual(float(cash+unrealized),result['summary']['final_equity'],places=5)
        self.assertTrue(result['provenance']['account_reconciled'])
        self.assertIn('no exchange liquidation',result['provenance']['product_limitations'])

    def test_chain_gas_is_applied_to_native_cash_not_posthoc_chart(self):
        result=self.run_product('chain_spot')
        cash,qty=Decimal(10000),Decimal(0)
        for fill in result['fills']:
            q,p,fee=map(lambda key:Decimal(str(fill[key])),['quantity','price','fee'])
            sign=1 if fill['side']=='BUY' else -1
            cash-=sign*q*p+fee;qty+=sign*q
        for cost in result['cost_events']:
            self.assertEqual(cost['kind'],'gas')
            self.assertEqual(cost['currency'],'USDT')
            self.assertTrue(cost['native_account_adjusted'])
            cash+=Decimal(str(cost['account_delta']))
        self.assertAlmostEqual(result['summary']['gas_cost'],0.75,places=8)
        self.assertAlmostEqual(float(cash),result['summary']['cash'],places=6)
        self.assertAlmostEqual(float(cash+qty*Decimal(str(result['summary']['last_price']))),result['summary']['final_equity'],places=6)
        self.assertTrue(result['provenance']['account_reconciled'])
        self.assertIn('not DEX AMM',result['provenance']['product_limitations'])

    def test_cost_product_binding_and_late_funding_are_rejected(self):
        from apps.api.event_data import fixture_document,validate_document,list_event_sources
        from apps.api.event_runner import run
        from apps.api.common import RunRequest
        from copy import deepcopy
        source=next(s for s in list_event_sources() if s['product']=='perpetual')
        with self.assertRaises(ValueError):run(RunRequest().model_dump(mode='json'),event_dataset_id=source['id'])
        doc=deepcopy(fixture_document('perpetual'))
        funding=next(e for e in doc['events'] if e['kind']=='funding')
        funding['available_at']='2026-08-01T00:10:00Z'
        funding['received_at']=funding['available_at']
        with self.assertRaises(ValueError):validate_document(doc)



class EnvironmentLifecycleReview(unittest.TestCase):
    def test_restart_marks_active_interrupted_without_restarting_or_changing_completed(self):
        from apps.api.environments import EnvironmentManager,EnvironmentConfig
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temporary:
            manager=EnvironmentManager(Path(temporary))
            active=manager.create(EnvironmentConfig(name='active',mode='fast_backtest'))
            complete=manager.create(EnvironmentConfig(name='done',mode='fast_backtest'))
            manager.update(active['id'],status='running')
            manager.update(complete['id'],status='completed',result={'summary':{'cash':123}})
            with patch('subprocess.Popen',side_effect=AssertionError('must not restart worker')):
                restarted=EnvironmentManager(Path(temporary))
                self.assertEqual(restarted.get(active['id'])['status'],'interrupted')
                self.assertEqual(restarted.get(complete['id'])['status'],'completed')
                self.assertEqual(restarted.get(complete['id'])['result']['summary']['cash'],123)
                self.assertEqual(restarted.workers,{})

    def test_export_contains_native_lifecycle_research_costs_and_safe_csv(self):
        from apps.api.environments import export_zip
        import io,zipfile
        record={'result':{'order_events':[{'type':'OrderRejected','reason':'=formula'}],
                          'research_events':[{'id':'source'}],'cost_events':[{'amount':-0.1}],
                          'native_account_report':[{'total':100}]}}
        with zipfile.ZipFile(io.BytesIO(export_zip(record))) as archive:
            self.assertTrue({'environment.json','order_events.csv','research_events.csv','cost_events.csv','native_account_report.csv'}<=set(archive.namelist()))
            self.assertIn("'=formula",archive.read('order_events.csv').decode('utf-8-sig'))
            self.assertEqual(json.loads(archive.read('environment.json')),record)

    def test_stopped_perpetual_does_not_charge_future_scheduled_cost(self):
        from apps.api.event_runner import run
        from apps.api.event_data import list_event_sources
        from apps.api.common import RunRequest,atomic_json
        import tempfile
        from pathlib import Path
        source=next(s for s in list_event_sources() if s['product']=='perpetual' and s['is_fixture'])
        config=RunRequest(fast_period=5,slow_period=12,product='perpetual',funding_mode='event_rate')
        with tempfile.TemporaryDirectory() as temporary:
            stop=Path(temporary)/'stop.json'
            def publish(path,value):
                atomic_json(path,value)
                if value.get('status')=='running' and value.get('cursor',0)>=80:stop.write_text('{}')
            with patch('apps.api.event_runner.atomic_json',side_effect=publish):
                result=run(config.model_dump(mode='json'),event_dataset_id=source['id'],stop_path=stop,progress_path=Path(temporary)/'progress.json')
            self.assertEqual(result['execution_status'],'stopped')
            self.assertEqual(result['cost_events'],[])
            self.assertEqual(result['summary']['funding_cost'],0)
            self.assertTrue(result['provenance']['account_reconciled'])

    def test_unpinned_native_version_rejected_before_engine_creation(self):
        from apps.api.event_runner import run
        from apps.api.common import RunRequest
        with patch('apps.api.event_runner.version',return_value='different'),patch('apps.api.event_runner.BacktestEngine',side_effect=AssertionError('must not build wrong version')):
            with self.assertRaisesRegex(RuntimeError,'pinned'):
                run(RunRequest().model_dump(mode='json'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
