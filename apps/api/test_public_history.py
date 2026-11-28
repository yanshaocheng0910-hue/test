"""Offline independent source/converter/registry checks; never writes user registries."""
import copy
import csv
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import pandas as pd

from scripts import import_public_history as source
from apps.api import datasets, event_data, funding_data, historical_evidence


class PublicHistoryReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        shutil.copytree(source.OUT / 'raw', cls.base / 'raw')
        cls.um = source.prepare_um(cls.base)
        cls.trace = source.prepare_tardis(cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_all_raw_receipts_fixed_urls_actual_size_and_sha(self):
        for name in source.URLS:
            raw, receipt = source.raw_checked(name, self.base)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), receipt['sha256'])
            self.assertEqual(len(raw), receipt['bytes'])
            self.assertEqual(receipt['url'], source.URLS[name])
            self.assertGreater(pd.Timestamp(receipt['retrieved_at']), pd.Timestamp('2026-11-01T00:00Z'))
            if name.endswith('.part'):
                self.assertEqual(len(raw), source.PREFIX_BYTES)
                self.assertEqual(receipt['status'], 206)
                self.assertTrue(receipt['partial_archive'])

    def test_zip_checksum_and_member_path_are_required(self):
        raw, _ = source.raw_checked('um_klines.zip', self.base)
        checksum, _ = source.raw_checked('um_klines.zip.CHECKSUM', self.base)
        self.assertTrue(source.checked_zip(raw, checksum, 'BTCUSDT-1h-2025-07.csv'))
        with self.assertRaises(ValueError):
            source.checked_zip(raw + b'bad', checksum, 'BTCUSDT-1h-2025-07.csv')
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as archive:
            archive.writestr('../BTCUSDT-1h-2025-07.csv', 'not a market')
        bad = out.getvalue()
        checksum = (source.sha(bad) + '  BTCUSDT-1h-2025-07.zip').encode()
        with self.assertRaises(ValueError):
            source.checked_zip(bad, checksum, 'BTCUSDT-1h-2025-07.csv')

    def test_744_perpetual_bars_are_exact_source_rows(self):
        raw = (self.base / 'extracted' / 'BTCUSDT-1h-2025-07.csv').read_text()
        original = list(csv.reader(io.StringIO(raw)))[1:]
        converted = list(csv.DictReader(io.StringIO((self.base / 'prepared' / 'binance-um-BTCUSDT-1h-2025-07.csv').read_text(encoding='utf-8'))))
        self.assertEqual(len(original), 744)
        self.assertEqual(len(converted), 744)
        self.assertIn('/futures/um/', source.URLS['um_klines.zip'])
        for before, after in zip(original, converted):
            self.assertEqual(pd.Timestamp(after['date']).value // 1000000, int(before[0]))
            for i, key in enumerate(('open', 'high', 'low', 'close', 'volume'), 1):
                self.assertEqual(Decimal(after[key]), Decimal(before[i]))

    def test_93_funding_rates_exact_mark_and_jitter_not_fabricated(self):
        document = json.loads((self.base / 'prepared' / 'binance-um-funding-2025-07-unbound.json').read_text(encoding='utf-8'))
        api = json.loads(source.raw_checked('um_funding_api.json', self.base)[0])
        by_time = {r['fundingTime']: r for r in api}
        self.assertEqual(len(document['events']), 93)
        seen = []
        for event in document['events']:
            stamp = pd.Timestamp(event['event_time']).value // 1000000
            remote = by_time[stamp]
            self.assertEqual(Decimal(str(event['payload']['rate'])), Decimal(remote['fundingRate']))
            self.assertEqual(Decimal(str(event['payload']['mark_price'])), Decimal(remote['markPrice']))
            self.assertEqual(event['event_time'], event['available_at'])
            self.assertLessEqual((stamp - source.START_MS) % 28800000, 60000)
            seen.append((stamp - source.START_MS) // 28800000)
        self.assertEqual(seen, list(range(93)))
        self.assertNotEqual(pd.Timestamp(document['events'][0]['event_time']).microsecond, 0)
        self.assertEqual(document['license']['id'], 'CC-BY-NC-SA-4.0')
        self.assertTrue(document['license']['commercial_use_requires_permission'])

    def test_trace_exact_original_rows_common_interval_and_no_invented_costs(self):
        doc = json.loads((self.base / 'prepared' / 'tardis-btcusdt-events.json').read_text(encoding='utf-8'))
        self.assertEqual(len(doc['events']), 3243)
        self.assertEqual(self.trace['sample_counts'], {'book_snapshot': 2700, 'trade': 543})
        self.assertEqual(doc['events'][0]['kind'], 'book_snapshot')
        rows = {kind: list(csv.DictReader(io.StringIO((self.base / 'extracted' / name).read_text(encoding='utf-8'))))
                for kind, name in [('book_snapshot', 'tardis_book.prefix.csv'), ('trade', 'tardis_trades.prefix.csv')]}
        start, end = (pd.Timestamp(self.trace[k]) for k in ('start', 'end_exclusive'))
        for event in doc['events']:
            before = rows[event['kind']][int(event['id'].rsplit('-', 1)[1])]
            self.assertEqual(pd.Timestamp(event['event_time']).value // 1000, int(before['timestamp']))
            self.assertEqual(pd.Timestamp(event['available_at']).value // 1000, int(before['local_timestamp']))
            self.assertTrue(start <= pd.Timestamp(event['available_at']) < end)
            self.assertLessEqual(pd.Timestamp(event['event_time']), pd.Timestamp(event['available_at']))
            if event['kind'] == 'trade':
                self.assertEqual(Decimal(str(event['payload']['price'])), Decimal(before['price']))
                self.assertEqual(Decimal(str(event['payload']['quantity'])), Decimal(before['amount']))
            else:
                for side in ('bids', 'asks'):
                    for i, level in enumerate(event['payload'][side]):
                        self.assertEqual(Decimal(str(level[0])), Decimal(before[f'{side}[{i}].price']))
                        self.assertEqual(Decimal(str(level[1])), Decimal(before[f'{side}[{i}].amount']))
        self.assertFalse(any(e['kind'] in ('funding', 'gas') for e in doc['events']))
        self.assertLess(self.trace['bytes'], 8 * 1024 * 1024)
        self.assertTrue(all(not a['gzip_full_crc_verified'] for a in self.trace['source_artifacts'][:2]))

    def test_first_book_records_match_pinned_nautilus_source_sample(self):
        sample = source.ROOT / 'nautilus_trader/tests/test_data/tardis/binance-futures_book_snapshot_5_BTCUSDT.csv'
        upstream = list(csv.DictReader(io.StringIO(sample.read_text(encoding='utf-8'))))
        downloaded = list(csv.DictReader(io.StringIO((self.base / 'extracted/tardis_book.prefix.csv').read_text(encoding='utf-8'))))
        self.assertGreater(len(upstream), 0)
        self.assertEqual(upstream, downloaded[:len(upstream)])

    def test_isolated_registration_idempotency_product_binding_and_attestation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(datasets, 'DATASETS_ROOT', root / 'datasets'), patch.object(event_data, 'EVENTS_ROOT', root / 'events'), patch.object(funding_data, 'FUNDING_ROOT', root / 'funding'), patch.object(historical_evidence, 'EVIDENCE_ROOT', root / 'evidence'), patch.object(historical_evidence, 'ARTIFACT_ROOT', self.base):
                a = source.register_all(self.base)
                b = source.register_all(self.base)
                self.assertFalse(b['market_created'])
                for key in ('market', 'funding', 'event'):
                    self.assertEqual(a[key]['id'], b[key]['id'])
                self.assertEqual(a['market']['product'], 'perpetual')
                self.assertEqual(a['funding']['market_dataset_id'], a['market']['id'])
                self.assertEqual(a['funding']['market_sha256'], a['market']['sha256'])
                self.assertEqual(a['event']['source_status'], 'source_artifact_verified')
                self.assertEqual(a['event']['source_kind'], 'public_historical_trace')
                document, _ = event_data.load_event_dataset(a['event']['id'])
                self.assertEqual(document['source_kind'], 'user_import_unverified')
                raw_path = self.base / 'raw/tardis_book.gz.part'
                raw = raw_path.read_bytes()
                try:
                    raw_path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                    with self.assertRaises(ValueError):
                        event_data.load_event_dataset(a['event']['id'])
                finally:
                    raw_path.write_bytes(raw)

    def test_gzip_bound_and_no_completion_claim(self):
        with self.assertRaises(ValueError):
            source.decode_gzip_prefix(b'x' * (source.PREFIX_BYTES + 1))
        with self.assertRaises(ValueError):
            source.decode_gzip_prefix(b'not gzip')
        self.assertIn('no final gzip CRC', ' '.join(self.trace['limitations']))


class RealNativeHistoryReview(unittest.TestCase):
    """Reads frozen real sources; engine runs in memory, no account clients or run stores."""
    @classmethod
    def setUpClass(cls):
        from apps.api import native_runner, event_runner
        cls.sources = json.loads((source.OUT / 'prepared/registered-sources.json').read_text(encoding='utf-8'))
        cls.config = {'dataset_id': cls.sources['market']['id'], 'funding_dataset_id': cls.sources['funding']['id'],
            'start': '2025-07-26', 'end': '2025-08-01', 'product': 'perpetual', 'funding_mode': 'event_rate',
            'fast_period': 5, 'slow_period': 12, 'initial_btc': .02, 'initial_position_mode': 'native_market_at_start'}
        cls.fast = native_runner.run(cls.config)
        cls.event = event_runner.run({**cls.config, 'funding_dataset_id': None},
            event_dataset_id=cls.sources['event']['id'])

    def check_margin_account(self, result):
        cash, quantity, average = Decimal('10000'), Decimal(0), Decimal(0)
        for fill in sorted(result['fills'], key=lambda f: pd.Timestamp(f['time'])):
            qty, price, fee = (Decimal(str(fill[k])) for k in ('quantity', 'price', 'fee'))
            if fill['side'] == 'BUY':
                average = (average * quantity + price * qty) / (quantity + qty)
                quantity += qty
            else:
                self.assertLessEqual(qty, quantity)
                cash += qty * (price - average)
                quantity -= qty
            cash -= fee
        cash += sum((Decimal(str(c['account_delta'])) for c in result['cost_events']), Decimal(0))
        equity = cash + quantity * (Decimal(str(result['summary']['last_price'])) - average)
        self.assertAlmostEqual(float(cash), result['summary']['cash'], places=5)
        self.assertAlmostEqual(float(equity), result['summary']['final_equity'], places=5)
        self.assertAlmostEqual(float(quantity), result['summary']['holding_quantity'], places=7)
        self.assertTrue(result['provenance']['account_reconciled'])
        self.assertFalse(result['provenance']['live_trading'])
        self.assertEqual(result['initialization']['filled_quantity'], .02)
        self.assertEqual(result['fills'][0]['purpose'], 'INITIALIZATION')
        self.assertGreater(result['summary']['fees'], 0)

    def test_real_fast_funding_each_settlement_mark_position_and_balance(self):
        result = self.fast
        self.check_margin_account(result)
        self.assertEqual(result['provenance']['dataset_id'], self.sources['market']['id'])
        self.assertEqual(result['provenance']['data_sha256'], self.sources['market']['sha256'])
        self.assertEqual(result['provenance']['funding_data_sha256'], self.sources['funding']['id'])
        self.assertEqual(len(result['cost_events']), 18)
        self.assertNotEqual(result['summary']['funding_cost'], 0)
        original, _ = funding_data.load_funding_dataset(self.sources['funding']['id'])
        original = {e['id']: e for e in original['events']}
        for cost in result['cost_events']:
            input_event = original[cost['id']]
            self.assertEqual(pd.Timestamp(cost['applied_at']), pd.Timestamp(input_event['available_at']))
            self.assertEqual(cost['mark_price'], input_event['payload']['mark_price'])
            self.assertEqual(cost['rate'], input_event['payload']['rate'])
            quantity = sum((Decimal(str(f['quantity'])) * (1 if f['side'] == 'BUY' else -1)
                for f in result['fills'] if pd.Timestamp(f['time']) < pd.Timestamp(cost['applied_at'])), Decimal(0))
            self.assertAlmostEqual(float(quantity), cost['position_quantity'], places=7)
            expected = quantity * Decimal(str(cost['mark_price'])) * Decimal(str(cost['rate']))
            self.assertAlmostEqual(float(expected), cost['amount'], places=7)
            self.assertAlmostEqual(cost['balance_after'] - cost['balance_before'], cost['account_delta'], places=7)
        for fill in result['fills']:
            self.assertLess(pd.Timestamp(fill['time']), pd.Timestamp('2025-08-01T00:00Z'))
            self.assertGreaterEqual(pd.Timestamp(fill['time']), pd.Timestamp(fill['decision_time']))

    def test_real_l2_and_trade_account_and_no_fake_funding_coverage(self):
        result = self.event
        self.check_margin_account(result)
        self.assertEqual(result['provenance']['source_status'], 'source_artifact_verified')
        self.assertEqual(result['provenance']['dataset_id'], self.sources['event']['id'])
        self.assertEqual(result['cost_events'], [])
        self.assertEqual(result['provenance']['cost_coverage']['provided_funding_events'], 0)
        self.assertIn('missing cost history', result['provenance']['cost_coverage']['completeness'])
        for fill in result['fills']:
            self.assertGreater(pd.Timestamp(fill['decision_time']), pd.Timestamp(fill['available_at']))
            self.assertGreaterEqual(pd.Timestamp(fill['time']), pd.Timestamp(fill['decision_time']))

    def test_real_open_margin_position_uses_unrealized_not_full_notional(self):
        from apps.api import native_runner
        result = native_runner.run({**self.config, 'end': '2025-07-27', 'fast_period': 300, 'slow_period': 500})
        self.check_margin_account(result)
        self.assertGreater(result['summary']['holding_quantity'], 0)
        self.assertNotEqual(result['summary']['unrealized_pnl'], 0)
        self.assertAlmostEqual(result['summary']['final_equity'], result['summary']['cash'] + result['summary']['unrealized_pnl'], places=6)
        self.assertGreater(abs(result['summary']['final_equity'] - result['summary']['cash'] - result['summary']['holding_value']), 100)

    def test_preflight_and_queue_reject_missing_cost_and_freeze_both_hashes(self):
        from apps.api import environments
        from apps.api.common import RunRequest
        from apps.api.main import RunManager, HTTPException
        good = RunRequest.model_validate(self.config)
        inspection = environments.preflight(environments.EnvironmentConfig(name='isolated review', mode='fast_backtest', run=good))
        self.assertTrue(inspection['ready'])
        self.assertEqual(inspection['dataset_snapshot']['funding']['sha256'], self.sources['funding']['id'])
        missing = RunRequest.model_validate({**self.config, 'funding_dataset_id': None})
        wrong_product = RunRequest.model_validate({**self.config, 'product': 'spot', 'funding_mode': 'not_applicable',
            'funding_dataset_id': None, 'initial_btc': 0, 'initial_position_mode': 'none'})
        for config in (missing, wrong_product):
            self.assertFalse(environments.preflight(environments.EnvironmentConfig(name='isolated review', mode='fast_backtest', run=config))['ready'])
        with tempfile.TemporaryDirectory() as temp:
            manager = RunManager(Path(temp))  # No start(), thread, subprocess or web service.
            for config in (missing, wrong_product):
                with self.assertRaises(HTTPException): manager.add(config)
            self.assertEqual(manager.list(), [])
            record = manager.add(good)
            self.assertEqual(record['dataset_snapshot']['funding']['id'], self.sources['funding']['id'])
            self.assertEqual(record['dataset_snapshot']['data_sha256'], self.sources['market']['sha256'])
            self.assertEqual(record['status'], 'queued')
            self.assertIsNone(manager.worker)

    def test_changing_future_funding_does_not_change_prior_equity_or_fills(self):
        from apps.api import native_runner
        doc, _ = funding_data.load_funding_dataset(self.sources['funding']['id'])
        doc = copy.deepcopy(doc)
        cutoff = pd.Timestamp(doc['events'][-1]['event_time'])
        doc['events'][-1]['payload']['mark_price'] *= 1.5
        raw = datasets.canonical(doc)
        key = source.sha(raw)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / (key + '.json')).write_bytes(raw)
            with patch.object(funding_data, 'FUNDING_ROOT', root):
                changed = native_runner.run({**self.config, 'funding_dataset_id': key})
        self.assertEqual([p for p in self.fast['series'] if pd.Timestamp(p['time']) < cutoff],
                         [p for p in changed['series'] if pd.Timestamp(p['time']) < cutoff])
        self.assertEqual([(f['time'], f['side'], f['quantity'], f['price']) for f in self.fast['fills'] if pd.Timestamp(f['time']) < cutoff],
                         [(f['time'], f['side'], f['quantity'], f['price']) for f in changed['fills'] if pd.Timestamp(f['time']) < cutoff])


if __name__ == '__main__':
    unittest.main()
