"""Independent reviewer tests: isolated in-memory bars, real Nautilus engine.

No production data edits, HTTP listener, live client, credential, or external request.
Run from D:/quant1 with the project's Python and PYTHONDONTWRITEBYTECODE=1.
"""
from __future__ import annotations

import hashlib
import json
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pandas as pd

from apps.api import common, native_runner, main
from starlette.testclient import TestClient

AUDIT_DIR = common.ROOT / 'output' / ('workbench-audit-isolated-' + str(uuid4()))


def fixture(values=None):
    if values is None:
        values = [100, 100, 100, 90, 90, 100, 110, 110,
                  100, 90, 90, 100, 110, 110, 100, 90,
                  90, 100, 110, 110, 110, 90, 90, 150]
    start = pd.Timestamp('2026-08-01', tz='UTC')
    prices = [100.0] * 600 + list(map(float, values))
    dates = pd.date_range(start - pd.Timedelta(hours=600), periods=len(prices), freq='1h')
    frame = pd.DataFrame({'date': dates, 'open': prices, 'high': [p+1 for p in prices],
                          'low': [p-1 for p in prices], 'close': prices, 'volume': 100.0})
    return frame, frame.iloc[600:].reset_index(drop=True)


def config(**overrides):
    return {'start': '2026-08-01', 'end': '2026-08-02', 'fast_period': 2,
            'slow_period': 3, 'capital': 10000.0, 'allocation_pct': 90.0,
            'fee_bps': 10.0, **overrides}


def native(values=None, **overrides):
    with patch.object(native_runner, 'select_frame', return_value=fixture(values)):
        return native_runner.run(config(**overrides))


class NativeAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = native()

    def test_real_engine_and_one_completed_bar_delay(self):
        result = self.result
        self.assertEqual(result['provenance']['engine'], 'NautilusTrader')
        self.assertEqual(result['provenance']['engine_version'], '1.231.0')
        self.assertTrue(result['provenance']['account_reconciled'])
        self.assertGreater(len(result['fills']), 2)
        closes = {pd.Timestamp(row.date) + pd.Timedelta(hours=1): row.close
                  for row in fixture()[1].itertuples()}
        for fill in result['fills']:
            signal, executed = pd.Timestamp(fill['signal_time']), pd.Timestamp(fill['time'])
            self.assertEqual(executed-signal, pd.Timedelta(hours=1))
            self.assertEqual(pd.Timestamp(fill['decision_time']), executed)
            # Upstream engine.pyx:7448-7454 exhausts bar/L1 size at one adverse
            # tick for residual MARKET volume, even when random slippage is off.
            adverse = (fill['price']-closes[executed]) * (1 if fill['side']=='BUY' else -1)
            self.assertGreaterEqual(adverse, -1e-8)
            self.assertLessEqual(adverse, 0.01000001)
            self.assertGreaterEqual(signal, pd.Timestamp('2026-08-01T01:00Z'))
        self.assertEqual(result['provenance']['selected_bars'], 24)
        self.assertEqual(result['provenance']['warmup_bars'], 600)
        self.assertEqual(len(result['series']), 24)
        self.assertEqual(result['series'][-1]['time'], '2026-08-02T00:00:00+00:00')

    def test_native_bar_volume_exhaustion_is_not_claimed_zero_slippage(self):
        self.assertGreater(len(self.result['fills']), len(self.result['orders']))
        self.assertIn('tick', str(self.result['provenance']).lower())
        self.assertIn('tick', str(common.metadata()['execution_model']).lower())

    def test_fees_cash_holdings_and_total_equity(self):
        result = self.result
        cash, holding, fees = Decimal('10000'), Decimal(0), Decimal(0)
        for fill in result['fills']:
            qty, px, fee = map(lambda n: Decimal(str(n)), (fill['quantity'], fill['price'], fill['fee']))
            self.assertAlmostEqual(float(fee), float(qty*px*Decimal('0.001')), delta=0.000001)
            fees += fee
            if fill['side'] == 'BUY':
                cash -= qty*px+fee
                holding += qty
            else:
                cash += qty*px-fee
                holding -= qty
            self.assertGreaterEqual(holding, 0)
            self.assertGreaterEqual(cash, 0)
        summary = result['summary']
        self.assertAlmostEqual(summary['fees'], float(fees), places=6)
        self.assertAlmostEqual(summary['cash'], float(cash), places=5)
        self.assertAlmostEqual(summary['holding_quantity'], float(holding), places=8)
        self.assertAlmostEqual(summary['final_equity'], float(cash+holding*Decimal(str(summary['last_price']))), places=5)
        self.assertAlmostEqual(result['series'][-1]['equity'], summary['final_equity'], places=5)
        for row in result['series']:
            self.assertAlmostEqual(row['equity'], row['cash']+row['holding_quantity']*row['close'], places=5)

    def test_future_price_perturbation_does_not_change_prefix(self):
        values = fixture()[1]['close'].tolist()
        # Only data from the thirteenth requested bar onward changes.
        altered = values[:12] + [p*3 for p in values[12:]]
        second = native(altered)
        cutoff = pd.Timestamp('2026-08-01T12:00Z')
        fields = ['side', 'quantity', 'price', 'fee', 'time', 'signal_time', 'decision_time']
        def prefix(result):
            return [{k: f[k] for k in fields} for f in result['fills'] if pd.Timestamp(f['time']) <= cutoff]
        self.assertEqual(prefix(self.result), prefix(second))
        self.assertEqual(self.result['series'][:12], second['series'][:12])

    def test_end_pending_signal_is_not_filled(self):
        self.assertTrue(self.result['provenance']['ending_pending_signal'])
        last_signal = self.result['signals'][-1]['time']
        self.assertEqual(last_signal, self.result['series'][-1]['time'])
        self.assertFalse(any(f['signal_time'] == last_signal for f in self.result['fills']))

    def test_open_terminal_position_is_valued_not_forced_closed(self):
        # Last bars remain above both averages; preserve the final long position.
        values = [100]*5 + [90, 90, 100, 110] + [110]*15
        result = native(values)
        self.assertGreater(result['summary']['holding_quantity'], 0)
        self.assertEqual(result['summary']['open_positions'], 1)
        self.assertEqual(result['fills'][-1]['side'], 'BUY')
        self.assertTrue(all(f['side'] != 'SELL' for f in result['fills']))
        self.assertGreater(result['summary']['holding_value'], 0)
        self.assertAlmostEqual(result['summary']['final_equity'],
                               result['summary']['cash']+result['summary']['holding_value'], places=5)

    def test_repeat_business_results_match(self):
        repeated = native()
        self.assertEqual(self.result['summary'], repeated['summary'])
        self.assertEqual(self.result['series'], repeated['series'])
        keys = ['side', 'quantity', 'price', 'fee', 'time', 'signal_time']
        self.assertEqual([{k: f[k] for k in keys} for f in self.result['fills']],
                         [{k: f[k] for k in keys} for f in repeated['fills']])


class InputAndDataAcceptance(unittest.TestCase):
    def test_invalid_requests_fail_closed(self):
        for bad in [{'fast_period': 60, 'slow_period': 20}, {'end': '2026-08-01'},
                    {'fee_bps': -1}, {'capital': float('nan')}, {'api_key': 'review-placeholder'},
                    {'dataset_id': '../other'}, {'fast_period': True}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                common.RunRequest.model_validate(config(**bad))

    def test_real_fixed_file_hash_and_end_exclusive(self):
        data = common.DATA_DIR/'binance'/'BTC_USDT-1h.feather'
        self.assertTrue(data.is_file(), 'Developer must provision dataset first; reviewer does not copy it')
        self.assertEqual(hashlib.sha256(data.read_bytes()).hexdigest(), common.DATA_SHA)
        full, selected = common.select_frame(common.RunRequest.model_validate(config()))
        self.assertEqual(len(full), 624)
        self.assertEqual(len(selected), 24)
        self.assertEqual(selected.date.min(), pd.Timestamp('2026-08-01T00:00Z'))
        self.assertEqual(selected.date.max(), pd.Timestamp('2026-08-01T23:00Z'))
        with self.assertRaises(ValueError):
            common.checked_bytes(data, '0'*64)
        with self.assertRaises(ValueError):
            common.select_frame(common.RunRequest.model_validate(config(start='2026-07-01', end='2026-07-02')))


class ApiAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # No lifespan/context manager: never start the real manager or listener.
        cls.manager = main.RunManager(AUDIT_DIR / 'api')
        main.app.state.manager = cls.manager
        cls.client = TestClient(main.app, base_url='http://127.0.0.1:8790', client=('127.0.0.1', 50000))

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_loopback_host_origin_and_fetch_site_boundary(self):
        self.assertEqual(self.client.get('/api/meta').status_code, 200)
        for headers in [{'host':'untrusted.example:8790'}, {'origin':'https://untrusted.example'},
                        {'origin':'null'}, {'sec-fetch-site':'cross-site'}]:
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get('/api/meta', headers=headers).status_code, 403)
        remote = TestClient(main.app, base_url='http://127.0.0.1:8790', client=('192.0.2.1', 50000))
        self.assertEqual(remote.get('/api/meta').status_code, 403)
        remote.close()

    def test_bad_mutations_rejected_and_success_only_queued(self):
        self.assertEqual(self.client.post('/api/runs', content='x=1').status_code, 415)
        self.assertEqual(self.client.post('/api/runs', content='x'*16385, headers={'content-type':'application/json'}).status_code, 413)
        self.assertEqual(self.client.post('/api/runs', json=config(fast_period=100, slow_period=20)).status_code, 422)
        self.assertEqual(self.client.post('/api/runs', json=config(start='2026-07-01', end='2026-07-02')).status_code, 422)
        self.assertEqual(self.client.post('/api/runs', json=config(api_key='review-placeholder')).status_code, 422)
        self.assertEqual(self.client.delete('/api/runs').status_code, 405)
        response = self.client.post('/api/runs', json=config())
        self.assertEqual(response.status_code, 202)
        record = response.json()
        self.assertEqual(record['status'], 'queued')
        self.assertIsNone(record['summary'])
        self.assertEqual(self.client.get('/api/runs/'+record['id']).json()['status'], 'queued')
        self.assertEqual(self.client.get('/api/runs/not-a-uuid').status_code, 404)
        self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_built_static_assets_have_browser_executable_mime(self):
        dist = common.ROOT / 'apps' / 'web' / 'dist'
        self.assertTrue((dist/'index.html').is_file())
        for suffix, mime in [('js','javascript'), ('css','text/css')]:
            assets = list((dist/'assets').glob('*.'+suffix))
            self.assertTrue(assets, suffix)
            for asset in assets:
                response = self.client.get('/assets/'+asset.name)
                self.assertEqual(response.status_code, 200)
                self.assertIn(mime, response.headers['content-type'])
                self.assertEqual(response.headers['x-content-type-options'], 'nosniff')


class JobAcceptance(unittest.TestCase):
    def test_restart_marks_running_interrupted_not_success(self):
        directory = AUDIT_DIR / 'recovery'
        manager = main.RunManager(directory)
        running = manager.add(common.RunRequest.model_validate(config(name='review-running')))
        complete = manager.add(common.RunRequest.model_validate(config(name='review-completed')))
        queued = manager.add(common.RunRequest.model_validate(config(name='review-queued')))
        manager.update(running['id'], status='running')
        manager.update(complete['id'], status='completed', summary={'review_marker': True})
        recovered = main.RunManager(directory)
        self.assertEqual(recovered.get(running['id'])['status'], 'interrupted')
        self.assertIsNone(recovered.get(running['id'])['summary'])
        self.assertEqual(recovered.get(complete['id'])['summary'], {'review_marker':True})
        self.assertEqual(recovered.queue.qsize(), 1)
        self.assertEqual(recovered.queue.get_nowait(), queued['id'])

    def test_real_child_success_and_failure_keep_history_distinct(self):
        manager = main.RunManager(AUDIT_DIR / 'worker')
        success = manager.add(common.RunRequest.model_validate(config(name='review-native-success')))
        failure = manager.add(common.RunRequest.model_validate(config(name='review-native-invalid-data')))
        # Corrupt only this isolated request record; fail closed in native child.
        manager.update(failure['id'], config=config(start='2026-07-01', end='2026-07-02'))
        manager.start()
        try:
            deadline = time.monotonic()+40
            while time.monotonic()<deadline:
                if manager.get(failure['id'])['status'] in {'completed','failed','interrupted'}:
                    break
                time.sleep(0.1)
            good, bad = manager.get(success['id']), manager.get(failure['id'])
            self.assertEqual(good['status'], 'completed')
            self.assertTrue(good['provenance']['account_reconciled'])
            self.assertEqual(len(good['series']), 24)
            self.assertEqual(bad['status'], 'failed')
            self.assertIsNone(bad['summary'])
            self.assertTrue(bad['error'])
        finally:
            manager.close()
        self.assertFalse(manager.worker.is_alive())
        self.assertIsNone(manager.process)


if __name__ == '__main__':
    unittest.main(verbosity=2)
