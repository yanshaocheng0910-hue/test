"""Read-only HTTP acceptance for user-visible runs; never launches external trading."""
import hashlib
import base64
import io
import json
from pathlib import Path
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = 'http://127.0.0.1:8790'


def get(path):
    with HTTP.open(BASE + path, timeout=30) as response:
        return response.status, response.headers, response.read()


def data(path):
    return json.loads(get(path)[2])


def main():
    caps = data('/api/environments/capabilities')
    assert {m['id'] for m in caps['modes']} == {'fast_backtest','event_replay','paper','testnet','small_live','live'}
    assert len(caps['venue_profiles']) == 16
    assert all(p['external_validation'] == 'not_performed' for p in caps['venue_profiles'])
    assert all(not p['authorized'] for p in caps['venue_profiles']), 'Acceptance assumes no external authorization; never start trading here'
    rows = data('/api/environments')['environments']
    evidence = []
    for row in rows:
        full = data('/api/environments/' + row['id'])
        assert full['config'] == row['config']
        result = full.get('result')
        if result:
            assert result['provenance']['account_reconciled'] is True
            assert result['provenance']['environment_id'] == row['id']
            if full['status'] == 'stopped':
                assert result['provenance']['partial'] is True
            exported = data('/api/environments/' + row['id'] + '/export')
            assert exported == full
            _, headers, raw = get('/api/environments/' + row['id'] + '/export.zip')
            assert headers.get_content_type() == 'application/zip'
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                assert json.loads(archive.read('environment.json')) == full
                for field in ['orders','fills','series','risk_decisions','order_events','research_events','cost_events']:
                    if result.get(field):
                        assert field+'.csv' in archive.namelist(), field
            package = data('/api/environments/' + row['id'] + '/export-package')
            package_raw = base64.b64decode(package['data'], validate=True)
            assert hashlib.sha256(package_raw).hexdigest() == package['sha256']
            with zipfile.ZipFile(io.BytesIO(package_raw)) as package_archive:
                assert json.loads(package_archive.read('environment.json')) == full
            evidence.append({'id':row['id'],'mode':row['mode'],'status':full['status'],
                             'fills':result['summary']['total_fills'],'partial':result['provenance'].get('partial'),
                             'product':full['config']['run'].get('product','spot'),'zip_sha256':hashlib.sha256(raw).hexdigest()})
        elif row['mode'] not in {'fast_backtest','event_replay','paper'}:
            inspect = data('/api/environments/' + row['id'] + '/preflight')
            assert not inspect['ready']
            assert any(c['id']=='credential_presence' and c['status']=='blocked' for c in inspect['checks'])
            assert any(c['id']=='prior_validation' and c['status']=='warning' for c in inspect['checks'])
            assert not row['attempts'], 'No external process should have been started'
            evidence.append({'id':row['id'],'mode':row['mode'],'ready':False,'attempts':0})
    assert any(r['mode']=='fast_backtest' and r.get('status')=='completed' for r in evidence)
    assert any(r['mode']=='event_replay' and r.get('status')=='completed' for r in evidence)
    assert any(r['mode']=='paper' and r.get('status')=='stopped' for r in evidence)
    summary={'scope':'HTTP read-only and export of actual local simulation records, not venue verification',
             'environments':evidence,'profiles':len(caps['venue_profiles']),
             'event_sources':[{'id':s['id'],'product':s.get('product'),'fixture':s.get('is_fixture')} for s in caps['event_sources']]}
    destination=ROOT/'output/env62-http-acceptance.json'
    from apps.api.common import atomic_json
    atomic_json(destination,summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    import sys
    sys.path.insert(0,str(ROOT))
    main()
