"""Read-only deployed data intake acceptance. --snapshot records a restart baseline."""
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
import urllib.request
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.1:8790'
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
OFFICIAL = 'd52f2bac2208ebf5aa49667ce20cc53a93e88d36cf5885e3369e70fc0eb33b2f'
CSV = '3fcf1731f4703c148ff8cd40fa9d81468a4f68f590eb2b505cfebe1bed3a6dfc'
JOB = '73a396da-8b03-4df1-ab2d-1881d4f9a7e4'
RUNS = [('f2b4f035-e856-4c51-9244-6f2036e5da6a', OFFICIAL, 2208, 36),
        ('70c7aa3d-3e13-49d4-b284-28f1a66f5f99', CSV, 144, 3)]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def request(path):
    with HTTP.open(BASE + path, timeout=15) as response:
        return response.headers, response.read()

def get(path):
    return json.loads(request('/api' + path)[1])

def files():
    return {str(p): sha(p) for directory in ['datasets', 'runs', 'dataset-jobs']
            for p in sorted((ROOT / 'data' / directory).rglob('*')) if p.is_file()}

class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('src'):
            self.paths.append(attrs['src'])
        if tag == 'link' and attrs.get('rel') == 'stylesheet':
            self.paths.append(attrs['href'])

def main():
    baseline = ROOT / 'output/data-restart-before.json'
    if '--snapshot' in sys.argv:
        assert not baseline.exists(), 'Keep existing baseline; do not overwrite evidence'
        baseline.write_text(json.dumps(files(), indent=2), encoding='utf-8')
        print('Saved data/run/job restart baseline:', len(files()), 'files')
        return
    before = json.loads(baseline.read_text(encoding='utf-8'))
    assert files() == before, 'Normal restart changed frozen data/records/jobs'
    legacy = json.loads((ROOT / 'output/data-audit-before.json').read_text(encoding='utf-8'))
    assert all(sha(Path(p)) == expected for p, expected in legacy['files_sha256'].items())
    datasets = {item['id']: item for item in get('/datasets')['datasets']}
    assert len(datasets) == 3 and all(d['validation_status'] == 'valid' for d in datasets.values())
    official, csv = datasets[OFFICIAL], datasets[CSV]
    assert official['rows'] == 2952 and csv['rows'] == 744
    assert official['source_status'] == 'official_archive_checksum_verified'
    assert csv['source_kind'] == 'user_csv' and csv['source_status'] != official['source_status']
    assert csv['raw_sha256'] == sha(ROOT / 'output/data-browser-fixtures/BTC_1h_2025-07_upload_ISO.csv')
    assert official['license']['commercial_use_requires_permission']
    assert len(official['source_artifacts']) == 4
    job = get('/dataset-jobs/' + JOB)
    assert job['status'] == 'completed' and job['dataset_id'] == OFFICIAL
    assert job['progress'] == {'completed': 4, 'total': 4}
    assert len(get('/dataset-jobs')['jobs']) == 1, 'Restart started an unexpected download job'
    result = {'checked_at': datetime.now(timezone.utc).isoformat(), 'url': BASE,
              'checks': {'restart_preserved_files': len(before), 'legacy_files_unchanged': 5,
                         'three_valid_distinct_versions': True, 'official_duplicate_reused': True,
                         'csv_raw_bytes_match_upload': True, 'no_automatic_restart_download': True},
              'runs': [], 'assets': {}}
    for run_id, dataset_id, count, fill_count in RUNS:
        run = get('/runs/' + run_id)
        assert run['status'] == 'completed' and run['config']['dataset_id'] == dataset_id
        assert run['provenance']['data_sha256'] == datasets[dataset_id]['sha256']
        assert run['provenance']['engine'] == 'NautilusTrader'
        assert run['provenance']['account_reconciled'] is True
        assert len(run['series']) == count and len(run['fills']) == fill_count
        stats = run['summary']
        assert abs(stats['final_equity'] - stats['cash'] - stats['holding_value']) < 0.0001
        result['runs'].append({'id': run_id, 'dataset_id': dataset_id, 'series_points': count,
                               'native_fills': fill_count, 'data_sha256': run['provenance']['data_sha256'],
                               'record_sha256': sha(ROOT / 'data/runs' / run_id / 'record.json')})
    assert len(get('/runs')['runs']) == 4
    parser = Assets()
    parser.feed(request('/')[1].decode())
    for path in parser.paths:
        headers, body = request(path)
        assert 'javascript' in headers['Content-Type'] if path.endswith('.js') else 'text/css' in headers['Content-Type']
        result['assets'][path] = {'content_type': headers['Content-Type'], 'sha256': hashlib.sha256(body).hexdigest()}
    destination = ROOT / 'output/data-http-acceptance.json'
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
