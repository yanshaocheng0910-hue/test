"""Isolated environment control tests. No real/test venue runs, no production records."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from . import environments as e
from .common import atomic_json


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manager = e.EnvironmentManager(self.root / 'instances')

    def tearDown(self):
        self.manager.close()
        self.tmp.cleanup()

    def config(self, mode='fast_backtest', **kwargs):
        return e.EnvironmentConfig(name='isolated test', mode=mode, **kwargs)

    def test_simulation_cannot_bind_external_profile(self):
        with self.assertRaises(ValueError):
            self.config(venue_profile_id='binance_spot_live')

    def test_immutable_config_and_recovery(self):
        config = self.config()
        record = self.manager.create(config)
        config.name = 'changed outside'
        self.assertEqual(self.manager.get(record['id'])['config']['name'], 'isolated test')
        self.manager.update(record['id'], status='running')
        another = e.EnvironmentManager(self.manager.directory)
        self.assertEqual(another.get(record['id'])['status'], 'interrupted')
        self.assertFalse(another.workers)

    def test_id_validation_and_missing(self):
        for value in ['../secret', 'ABC', '00000000-0000-0000-0000-000000000000']:
            with self.assertRaises((ValueError, OSError)):
                self.manager.get(value)

    def test_no_account_preflight_blocks_all_external_modes_without_launch(self):
        with patch.object(e, 'AUTH_FILE', self.root / 'absent.json'), patch.dict(os.environ, {}, clear=True):
            with patch.object(e.subprocess, 'Popen', side_effect=AssertionError('No venue process')):
                for mode in ['testnet', 'small_live', 'live']:
                    config = self.config(mode, venue_profile_id='binance_spot_' + mode, skip_validation=True)
                    result = e.preflight(config)
                    self.assertFalse(result['ready'])
                    prior = next(c for c in result['checks'] if c['id'] == 'prior_validation')
                    self.assertEqual(prior['status'], 'warning')
                    row = self.manager.create(config)
                    self.assertEqual(self.manager.start(row['id'])['status'], 'blocked')

    def authorization(self, mode='testnet'):
        return dict(enabled=True, dedicated_account_confirmed=True, account_ref='one-account',
                    authorized_modes=[mode], instrument_ids=['BTCUSDT.BINANCE'],
                    approved_instruments=['BTCUSDT.BINANCE'], limits=dict(capital_cap=10000000,
                    max_order_notional=10000000,max_position_notional=10000000,
                    max_drawdown_limit_pct=100,daily_loss_limit=10000000))

    def test_skip_validation_not_a_gate_when_other_conditions_met(self):
        profile = e.profile_by_id('binance_spot_testnet')
        sentinel = {v:'unusable-test-sentinel' for v in e.required_credentials(profile).values()}
        with patch.object(e, 'authorizations', return_value={'binance_spot_testnet': self.authorization()}), patch.dict(os.environ, sentinel):
            result = e.preflight(self.config('testnet', venue_profile_id='binance_spot_testnet', skip_validation=True))
            self.assertTrue(result['ready'], result)
            self.assertNotIn('unusable-test-sentinel', json.dumps(result))

    def test_bad_authorization_numbers_fail_closed(self):
        profile = e.profile_by_id('binance_spot_testnet')
        sentinel = {v:'unusable-test-sentinel' for v in e.required_credentials(profile).values()}
        for amount in [True, float('inf'), float('nan'), -1, '10000000']:
            auth = self.authorization()
            auth['limits']['max_order_notional'] = amount
            with patch.object(e, 'authorizations', return_value={'binance_spot_testnet':auth}), patch.dict(os.environ,sentinel):
                self.assertFalse(e.preflight(self.config('testnet',venue_profile_id='binance_spot_testnet'))['ready'])

    def test_profile_uses_required_not_optional_secrets(self):
        p = e.profile_by_id('hyperliquid_spot_testnet')
        self.assertEqual(set(e.required_credentials(p)), {'private_key'})

    def test_live_confirmation_cannot_be_omitted(self):
        record = self.manager.create(self.config('live', venue_profile_id='binance_spot_live'))
        with patch.object(e, 'preflight', return_value={'ready':True}), patch.object(e.subprocess, 'Popen', side_effect=AssertionError('No process')):
            with self.assertRaisesRegex(ValueError, '二次确认'):
                self.manager.start(record['id'])

    def test_same_account_different_profiles_is_mutually_exclusive(self):
        first = self.manager.create(self.config('testnet',venue_profile_id='binance_spot_testnet'))
        second = self.manager.create(self.config('live',venue_profile_id='binance_spot_live'))
        event = threading.Event()
        thread = threading.Thread(target=lambda:event.wait(2), daemon=True)
        thread.start()
        self.manager.workers[first['id']] = thread
        self.manager.update(first['id'],account_ref='one-account')
        try:
            with patch.object(e,'preflight',return_value={'ready':True}), patch.object(e,'authorizations',return_value={'binance_spot_live':self.authorization('live')}):
                with self.assertRaisesRegex(ValueError, '跨 profile'):
                    self.manager.start(second['id'],'启动真实交易:'+second['id'])
        finally:
            event.set();thread.join()

    def test_stop_only_signals_owned_attempt_not_another_environment(self):
        one=self.manager.create(self.config());two=self.manager.create(self.config())
        self.manager.update(one['id'],status='running',attempt_id='test-attempt')
        self.manager.stop(one['id'])
        self.assertEqual(self.manager.get(one['id'])['status'],'stopping')
        self.assertTrue((self.manager.directory/one['id']/'attempts/test-attempt/stop.json').exists())
        self.assertEqual(self.manager.get(two['id'])['status'],'draft')

    def test_compare_requires_complete_and_matching_conditions(self):
        one=self.manager.create(self.config());two=self.manager.create(self.config())
        compared=self.manager.compare([one['id'],two['id']])
        self.assertFalse(compared['comparable'])
        self.assertTrue(compared['issues'])
        with self.assertRaises(ValueError):self.manager.compare([one['id'],one['id']])

    def test_export_has_raw_json_and_safe_csv(self):
        import io,zipfile
        record={'result':{'orders':[{'note':'=cmd','quantity':-1.5}]}}
        with zipfile.ZipFile(io.BytesIO(e.export_zip(record))) as archive:
            self.assertEqual(json.loads(archive.read('environment.json')),record)
            self.assertIn("'=cmd",archive.read('orders.csv').decode('utf-8-sig'))


if __name__ == '__main__':unittest.main(verbosity=2)
