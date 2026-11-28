"""Independent dataset acceptance: isolated storage, synthetic inputs, real native engine.

Writes only output/data-audit-*; never creates fake jobs in the user's data/runs.
No HTTP listener, real external download, account connection, or credentials.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pandas as pd
import httpx

ROOT = Path(__file__).resolve().parents[2]
ISOLATED = ROOT / 'output' / ('data-audit-isolated-' + str(uuid4()))


def bars(scale=1.0):
    prices = [100.0] * 600 + ([100, 90, 90, 100, 110, 110, 100, 90] * 6)
    prices = [round(p*scale, 2) for p in prices]
    return pd.DataFrame({
        'date': pd.date_range('2025-07-07', periods=len(prices), freq='1h', tz='UTC'),
        'open': prices, 'high': [p+1 for p in prices], 'low': [p-1 for p in prices],
        'close': prices, 'volume': [10000.0] * len(prices),
    })


def csv_bytes(frame=None, unit='iso'):
    frame = bars() if frame is None else frame
    out = io.StringIO(newline='')
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(['date', 'open', 'high', 'low', 'close', 'volume'])
    for row in frame.itertuples(index=False):
        stamp = row.date.isoformat() if unit == 'iso' else int(row.date.value // (1000000 if unit == 'ms' else 1000))
        writer.writerow([stamp, row.open, row.high, row.low, row.close, row.volume])
    return out.getvalue().encode('utf-8')


def month_archive(month='2025-07', *, member=None, extra=False, oversized=False):
    start = pd.Timestamp(month+'-01', tz='UTC')
    end = start+pd.offsets.MonthBegin(1)
    unit = 'us' if month >= '2025-01' else 'ms'
    divisor, scale = (1000, 1000000) if unit=='us' else (1000000, 1000)
    content = io.StringIO(newline='')
    writer = csv.writer(content, lineterminator='\n')
    for stamp in pd.date_range(start,end-pd.Timedelta(hours=1),freq='1h'):
        opened = stamp.value//divisor
        writer.writerow([opened,100,101,99,100,10000,opened+3600*scale-1,1000000,10,5000,500000,0])
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member or f'BTCUSDT-1h-{month}.csv', b'x'*(2*1024*1024+1) if oversized else content.getvalue())
        if extra:
            archive.writestr('unexpected.txt','review')
    raw=buf.getvalue()
    checksum=f'{hashlib.sha256(raw).hexdigest()}  BTCUSDT-1h-{month}.zip\n'.encode('ascii')
    return raw,checksum


class DatasetAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from apps.api import datasets
        cls.ds = datasets
        cls.patches = [patch.object(datasets, field, ISOLATED / name)
                       for field, name in [('DATASETS_ROOT', 'datasets'), ('PREVIEWS_ROOT', 'previews'), ('JOBS_ROOT', 'jobs')]]
        for item in cls.patches:
            item.start()

    @classmethod
    def tearDownClass(cls):
        for item in reversed(cls.patches):
            item.stop()

    def request(self, scale=1.0, **kw):
        return self.ds.CSVRequest(**{'name':'review-synthetic', 'csv':csv_bytes(bars(scale)).decode(),
                                  'source_note':'Reviewer-generated synthetic fixture, not actual exchange data', 'time_unit':'iso', **kw})

    def preview(self, scale=1.0):
        return self.ds.preview_csv(self.request(scale))

    def freeze(self, preview):
        return self.ds.freeze_csv(self.ds.FreezeRequest(preview_id=preview['preview_id'], preview_sha256=preview['preview_sha256']))

    def test_iso_ms_us_have_same_utc_values(self):
        results = [self.ds.parse_csv(csv_bytes(unit=u), u) for u in ('iso', 'ms', 'us')]
        for frame in results:
            self.assertEqual(len(frame), 648)
            self.assertEqual(pd.Timestamp(frame.date.iloc[0]), pd.Timestamp('2025-07-07T00:00Z'))
            self.assertEqual(pd.Timestamp(frame.date.iloc[-1]), pd.Timestamp('2025-08-02T23:00Z'))
            self.assertEqual(frame.close.tolist(), bars().close.tolist())
        pd.testing.assert_frame_equal(results[0], results[1])
        pd.testing.assert_frame_equal(results[1], results[2])

    def test_bad_values_time_order_and_gaps_fail_closed(self):
        cases = {}
        for name, column, value in [('NaN', 'close', float('nan')), ('Inf', 'high', float('inf')),
                                    ('negative_volume', 'volume', -1), ('negative_price', 'low', -1),
                                    ('invalid_ohlc', 'high', 1), ('excess_price_precision', 'close', 123.456)]:
            frame = bars(); frame.loc[601, column] = value; cases[name] = frame
        frame = bars(); frame.loc[601, 'date'] += pd.Timedelta(minutes=1); cases['not_on_hour'] = frame
        frame = bars(); frame.loc[601, 'date'] = frame.loc[600, 'date']; cases['duplicate'] = frame
        cases['reversed'] = bars().iloc[::-1].reset_index(drop=True)
        cases['gap'] = bars().drop(index=601).reset_index(drop=True)
        frame = bars(); frame['date'] += pd.Timestamp.now(tz='UTC').ceil('D') - frame.date.min(); cases['future_unclosed'] = frame
        for name, frame in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.ds.parse_csv(csv_bytes(frame), 'iso')

    def test_preview_binding_frozen_idempotency_and_untrusted_source(self):
        preview = self.preview()
        with self.assertRaises((ValueError, KeyError)):
            self.ds.freeze_csv(self.ds.FreezeRequest(preview_id=preview['preview_id'], preview_sha256='0'*64))
        first = self.freeze(preview)
        repeated = self.freeze(preview)
        self.assertTrue(first['created'])
        self.assertFalse(repeated['created'])
        self.assertEqual(first['dataset']['id'], repeated['dataset']['id'])
        frame, descriptor = self.ds.load_dataset(first['dataset']['id'])
        self.assertEqual(frame.close.tolist(), bars().close.tolist())
        self.assertNotIn(descriptor['source_status'], ['verified', 'official', 'official_verified'])
        self.assertFalse(descriptor.get('verified', False))
        self.assertIn('review', json.dumps(descriptor).lower())

    def test_preview_sample_contract_preserves_bom_and_actual_note(self):
        note = 'review-unique-source-note; Binance is a user label, not official provenance'
        raw = b'\xef\xbb\xbf' + csv_bytes()
        preview = self.ds.preview_csv(self.request(csv=raw.decode('utf-8'), source_note=note))
        self.assertTrue(preview['valid'])
        self.assertEqual(preview['raw_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertIsInstance(preview['sample'][0], dict)
        self.assertIn('date', preview['sample'][0])
        self.assertEqual(preview['sample'][0]['close'], 100)
        self.assertIn(note, preview['source_note'])
        descriptor = self.freeze(preview)['dataset']
        self.assertEqual(descriptor['source_status'], 'unverified')
        self.assertEqual(descriptor['raw_sha256'], hashlib.sha256(raw).hexdigest())

    def test_changed_preview_bytes_and_changed_frozen_data_are_rejected(self):
        preview = self.preview(1.11)
        original = self.ds.PREVIEWS_ROOT / preview['preview_id'] / 'original.csv'
        original.write_bytes(original.read_bytes()+b'\n')
        with self.assertRaises(ValueError):
            self.freeze(preview)
        good = self.freeze(self.preview(1.12))['dataset']
        frozen = self.ds.DATASETS_ROOT / good['id'] / 'data.feather'
        content = frozen.read_bytes()
        frozen.write_bytes(content+b'x')
        with self.assertRaises(ValueError):
            self.ds.load_dataset(good['id'])
        invalid = next(d for d in self.ds.list_datasets() if d['id']==good['id'])
        self.assertEqual(invalid['validation_status'], 'invalid')
        frozen.write_bytes(content)

    def test_csv_size_limit_and_invalid_time_units(self):
        with self.assertRaises(ValueError):
            self.ds.parse_csv(b'x'*(2*1024*1024+1), 'iso')
        with self.assertRaises(ValueError):
            self.ds.parse_csv(csv_bytes(unit='ms'), 'seconds')
        with self.assertRaises(ValueError):
            self.ds.parse_csv(csv_bytes(unit='us'), 'ms')
        result = self.ds.preview_csv(self.request(csv='date,open,high,low,close,volume\n'))
        self.assertFalse(result['valid'])
        self.assertFalse(result['preview_id'])
        self.assertTrue(result['errors'])

    def test_two_dataset_ids_select_different_real_native_inputs(self):
        from apps.api import native_runner
        first, second = self.freeze(self.preview(1.0))['dataset'], self.freeze(self.preview(1.7))['dataset']
        self.assertNotEqual(first['id'], second['id'])
        results = []
        for descriptor in (first, second):
            result = native_runner.run({'name':'isolated dataset validation','dataset_id':descriptor['id'],
                'start':'2025-08-01','end':'2025-08-03','fast_period':2,'slow_period':3,
                'capital':10000.0,'allocation_pct':90.0,'fee_bps':10.0})
            self.assertEqual(result['provenance']['dataset_id'], descriptor['id'])
            self.assertEqual(result['provenance']['data_sha256'], descriptor['sha256'])
            self.assertTrue(result['provenance']['account_reconciled'])
            self.assertGreater(len(result['fills']), 1)
            self.assertEqual(len(result['series']), 48)
            results.append(result)
        self.assertNotEqual(results[0]['provenance']['data_sha256'], results[1]['provenance']['data_sha256'])
        self.assertNotEqual(results[0]['series'][0]['close'], results[1]['series'][0]['close'])
        self.assertAlmostEqual(results[1]['series'][0]['close']/results[0]['series'][0]['close'], 1.7)
        for d, result in zip((first, second), results):
            (ISOLATED / ('native-'+d['id']+'.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')

    def test_original_legacy_and_completed_records_are_unchanged(self):
        baseline = json.loads((ROOT/'output/data-audit-before.json').read_text(encoding='utf-8'))
        for name, expected in baseline['files_sha256'].items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256(Path(name).read_bytes()).hexdigest(), expected)

    def test_monthly_zip_checksum_units_member_and_size_limits(self):
        for month in ('2024-12','2025-07'):
            raw, checksum = month_archive(month)
            frame, receipt = self.ds.decode_archive(raw, checksum, month)
            self.assertEqual(frame.date.min(), pd.Timestamp(month+'-01',tz='UTC'))
            self.assertEqual(len(frame), 744)
            self.assertEqual(receipt['time_unit'], 'us' if month>='2025-01' else 'ms')
            self.assertEqual(receipt['raw_sha256'], hashlib.sha256(raw).hexdigest())
        raw, checksum = month_archive()
        with self.assertRaises(ValueError):
            self.ds.decode_archive(raw, b'0'*64+b'  BTCUSDT-1h-2025-07.zip', '2025-07')
        with self.assertRaises(ValueError):
            self.ds.decode_archive(raw, checksum.replace(b'2025-07',b'2025-08'), '2025-07')
        for options in ({'member':'../BTCUSDT-1h-2025-07.csv'}, {'extra':True}, {'oversized':True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.ds.decode_archive(*month_archive(**options), '2025-07')

    def test_only_fixed_https_and_no_redirect_or_ambient_proxy(self):
        allowed = 'https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-07.zip'
        bad = [allowed.replace('https:','http:'), allowed+'?url=http://localhost',
               allowed.replace('data.binance.vision','untrusted.example'), 'file:///local',
               allowed.replace('/BTCUSDT/','/ETHUSDT/')]
        with patch.object(self.ds.httpx,'Client') as constructor:
            for url in bad:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    self.ds.fetch_public(url,limit=100,deadline=time.monotonic()+5,stopping=threading.Event())
            constructor.assert_not_called()
        original_client=httpx.Client
        observed=[]
        def create_client(**kwargs):
            observed.append(kwargs)
            return original_client(transport=httpx.MockTransport(lambda request:httpx.Response(302,headers={'location':'http://127.0.0.1/'},stream=httpx.ByteStream(b''))),**kwargs)
        with patch.object(self.ds.httpx,'Client',side_effect=create_client), self.assertRaises(ValueError):
            self.ds.fetch_public(allowed,limit=100,deadline=time.monotonic()+5,stopping=threading.Event())
        self.assertEqual(len(observed),1)
        self.assertFalse(observed[0]['follow_redirects'])
        self.assertFalse(observed[0]['trust_env'])
        with self.assertRaises(ValueError):
            self.ds.DownloadRequest.model_validate({'url':allowed})
        for first,last in [('2025-13','2025-13'),('2025-10','2025-07'),('2024-01','2025-02'),('2099-01','2099-01')]:
            with self.subTest(first=first,last=last), self.assertRaises(ValueError):
                self.ds.months_between(first,last)

    def test_official_download_pipeline_mock_transport_partial_failure_and_jobs(self):
        # Synthetic ZIPs exercise the real parsing/freezing path. This is NOT
        # evidence of a successful external official download; root tests that.
        raw, checksum = month_archive()
        urls=[]
        def fetch(url, **kwargs):
            urls.append(url)
            if '2025-08' in url:
                raise ValueError('isolated HTTP 404 simulation')
            return checksum if url.endswith('.CHECKSUM') else raw
        request=self.ds.DownloadRequest(start_month='2025-07',end_month='2025-07')
        started=pd.Timestamp.now(tz='UTC')
        with patch.object(self.ds,'fetch_public',side_effect=fetch):
            result=self.ds.download_snapshot(request,progress=lambda *args:None,stopping=threading.Event(),evidence_dir=ISOLATED/'download-evidence')
        descriptor=result['dataset']
        self.assertEqual(descriptor['source_status'],'official_archive_checksum_verified')
        self.assertEqual(descriptor['license']['id'],'CC-BY-NC-SA-4.0')
        self.assertTrue(descriptor['license']['commercial_use_requires_permission'])
        self.assertGreaterEqual(pd.Timestamp(descriptor['source_artifacts'][0]['retrieved_at']),started)
        self.assertEqual(len(urls),2)
        before={d['id'] for d in self.ds.list_datasets()}
        with patch.object(self.ds,'fetch_public',side_effect=fetch), self.assertRaises(ValueError):
            self.ds.download_snapshot(self.ds.DownloadRequest(start_month='2025-07',end_month='2025-08'),progress=lambda *args:None,stopping=threading.Event(),evidence_dir=ISOLATED/'failed-download-evidence')
        self.assertEqual({d['id'] for d in self.ds.list_datasets()},before)
        jobs=self.ds.DatasetJobs(directory=ISOLATED/'job-state')
        with patch.object(self.ds,'fetch_public',side_effect=fetch):
            success=jobs.add(request); jobs.worker.join(timeout=10)
            self.assertEqual(jobs.get(success['id'])['status'],'completed')
            failure=jobs.add(self.ds.DownloadRequest(start_month='2025-08',end_month='2025-08')); jobs.worker.join(timeout=10)
            self.assertEqual(jobs.get(failure['id'])['status'],'failed')
            self.assertIsNone(jobs.get(failure['id'])['dataset_id'])
        jobs.update(failure['id'],status='running')
        recovered=self.ds.DatasetJobs(directory=jobs.directory)
        self.assertEqual(recovered.get(failure['id'])['status'],'interrupted')
        self.assertEqual(recovered.get(success['id'])['status'],'completed')
        jobs.close(); recovered.close()

    def test_new_api_csv_preview_freeze_listing_and_boundaries(self):
        from apps.api import main
        from starlette.testclient import TestClient
        main.app.state.dataset_jobs=self.ds.DatasetJobs(directory=ISOLATED/'api-jobs')
        client=TestClient(main.app,base_url='http://127.0.0.1:8790',client=('127.0.0.1',50000))
        try:
            request=self.request(1.33).model_dump()
            response=client.post('/api/datasets/preview-csv',json=request)
            self.assertEqual(response.status_code,200)
            preview=response.json();self.assertTrue(preview['valid'])
            response=client.post('/api/datasets/freeze-csv',json={k:preview[k] for k in ('preview_id','preview_sha256')})
            self.assertEqual(response.status_code,200)
            identifier=response.json()['dataset']['id']
            self.assertIn(identifier,[d['id'] for d in client.get('/api/datasets').json()['datasets']])
            self.assertEqual(client.post('/api/datasets/freeze-csv',json={'preview_id':preview['preview_id'],'preview_sha256':'0'*64}).status_code,422)
            self.assertEqual(client.post('/api/datasets/preview-csv',json=request,headers={'origin':'https://untrusted.example'}).status_code,403)
            self.assertEqual(client.post('/api/dataset-jobs',json={'url':'http://127.0.0.1/'}).status_code,422)
            self.assertEqual(client.get('/api/dataset-jobs/not-a-uuid').status_code,404)
            self.assertEqual(client.post('/api/datasets/preview-csv',content='x'*(3*1024*1024+1),headers={'content-type':'application/json'}).status_code,413)
        finally:
            client.close();main.app.state.dataset_jobs.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
