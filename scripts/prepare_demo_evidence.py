"""Read-only recording preparation: existing evidence, never launch any strategy."""
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'output' / 'demo-ready'
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CASES = [
    ('01-fast-spot', 'c912825c-59fc-40af-859a-1c5f31c99aac'),
    ('02-fast-perpetual-funding', 'bbbbd6a0-6afe-4899-b301-5cdb63a45f04'),
    ('03-real-l2-60seconds', '255f6549-b45c-4737-a283-2f84ddac1196'),
    ('04-paper-stopped', '3649aa27-0e7b-48b5-9f22-9774fb47a2f9'),
    ('06-small-live-blocked', 'fa75a5b3-1880-497e-8922-30220e16c1f2'),
    ('07-live-blocked', '008fdacd-f57c-4508-b2c7-88cd558d6ec1'),
]


def get(path):
    with HTTP.open('http://127.0.0.1:8790/api'+path, timeout=15) as response:
        return json.load(response)


def main():
    OUT.mkdir(exist_ok=True)
    manifest = {'scope':'saved_evidence_for_desktop_recording', 'new_orders_sent':0,
        'warning':'保存的真实运行记录，不冒充录屏时重新执行；本人旁白尚未录制。', 'cases':[]}
    for name, identifier in CASES:
        record=get('/environments/'+identifier)
        assert record['status'] in {'completed','stopped','draft'}
        payload={'record':record}
        if record['mode'] in {'small_live','live'}:
            payload['preflight']=get('/environments/'+identifier+'/preflight')
            assert not payload['preflight']['ready']
        raw=json.dumps(payload,ensure_ascii=False,indent=2).encode('utf-8')
        path=OUT/(name+'.json');path.write_bytes(raw)
        manifest['cases'].append({'file':str(path),'id':identifier,'name':record['name'],'status':record['status'],
            'sha256':hashlib.sha256(raw).hexdigest()})
    receipt=get('/testnet-acceptance')
    assert receipt['passed'] and receipt['final_open_order_count']==0
    assert len(receipt['orders'])==3 and len(receipt['fills'])==2
    raw=json.dumps(receipt,ensure_ascii=False,indent=2).encode('utf-8')
    path=OUT/'05-native-testnet-acceptance.json';path.write_bytes(raw)
    manifest['cases'].insert(4, {'file':str(path),'name':'原生 Testnet 受控验收（含恢复）','status':'passed',
        'sha256':hashlib.sha256(raw).hexdigest()})
    (OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'directory':str(OUT),'cases':len(manifest['cases']),'new_orders_sent':0},ensure_ascii=False))


if __name__=='__main__':main()
