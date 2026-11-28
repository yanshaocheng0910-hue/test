"""Bounded, key-free primary-source history acquisition and deterministic conversion.

Only --fetch contacts public data hosts. This script does not connect trading clients,
start services, or trade. --register explicitly freezes verified prepared records
in local immutable registries; --prepare alone does not register anything.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen
import uuid
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'public-history'
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
MONTH = '2025-07'
START_MS, END_MS = 1751328000000, 1754006400000
PREFIX_BYTES = 262144
URLS = {
 'um_klines.zip':'https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2025-07.zip',
 'um_funding.zip':'https://data.binance.vision/data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2025-07.zip',
 'um_funding_api.json':'https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&startTime=1751328000000&endTime=1754006399999&limit=1000',
 'tardis_book.gz.part':'https://datasets.tardis.dev/v1/binance-futures/book_snapshot_5/2020/09/01/BTCUSDT.csv.gz',
 'tardis_trades.gz.part':'https://datasets.tardis.dev/v1/binance-futures/trades/2020/09/01/BTCUSDT.csv.gz',
 'binance_public_data_README.md':'https://raw.githubusercontent.com/binance/binance-public-data/master/README.md',
 'tardis_public_sample_policy.md':'https://docs.tardis.dev/downloadable-csv-files/overview.md',
 'binance_data_terms.md':'https://raw.githubusercontent.com/binance/binance-public-data/master/TERMS_AND_CONDITIONS.md',
 'tardis_csv_schema.md':'https://docs.tardis.dev/downloadable-csv-files/data-types.md',
}
for _name in ('um_klines.zip','um_funding.zip'):
    URLS[_name+'.CHECKSUM'] = URLS[_name]+'.CHECKSUM'


def sha(raw): return hashlib.sha256(raw).hexdigest()
def canonical(value): return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')
def now(): return datetime.now(timezone.utc).isoformat()


def write_atomic(path, raw):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        if path.read_bytes()==raw:return
        history=path.parent/'history';history.mkdir(exist_ok=True)
        shutil.copy2(path,history/(path.name+'-'+uuid.uuid4().hex))
    tmp=path.with_name('.'+path.name+'.tmp-'+uuid.uuid4().hex)
    with tmp.open('xb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    os.replace(tmp,path)


def _fetch_once(name, output=OUT):
    url=URLS[name]
    partial=name.endswith('.part')
    headers={'User-Agent':'Quant1-Public-History-Audit/1.0','Accept-Encoding':'identity'}
    if partial:headers['Range']=f'bytes=0-{PREFIX_BYTES-1}'
    limit=PREFIX_BYTES if partial else 2*1024*1024
    with urlopen(Request(url,headers=headers),timeout=25) as response:
        if urlparse(response.url).hostname not in {'data.binance.vision','fapi.binance.com','datasets.tardis.dev','raw.githubusercontent.com','docs.tardis.dev','s3.us-east-1.wasabisys.com'}:
            raise ValueError('Unexpected redirect host')
        if urlparse(response.url).hostname=='s3.us-east-1.wasabisys.com' and not urlparse(response.url).path.startswith('/datasets.tardis.dev/v1/binance-futures/'):
            raise ValueError('Unexpected provider object path')
        if partial and response.status!=206:raise ValueError('Server did not honor bounded Range')
        raw=response.read(limit+1)
        if len(raw)>limit:raise ValueError('Public response exceeds bounded limit')
        content_range=response.headers.get('Content-Range')
        if partial:
            match=re.fullmatch(r'bytes 0-(\d+)/(\d+)',content_range or '')
            if not match or int(match[1])+1!=len(raw):raise ValueError('Invalid partial response boundary')
        receipt={'url':url,'final_url':urlunparse(urlparse(response.url)._replace(query='',fragment='')),'status':response.status,'bytes':len(raw),'sha256':sha(raw),
                 'retrieved_at':now(),'content_range':content_range,'etag':response.headers.get('ETag'),
                 'last_modified':response.headers.get('Last-Modified'),'partial_archive':partial,
                 'path':'raw/'+name,'local_file':str(Path(output)/'raw'/name)}
    write_atomic(Path(output)/'raw'/name,raw)
    write_atomic(Path(output)/'raw'/(name+'.receipt.json'),canonical(receipt))
    return receipt


def fetch_one(name, output=OUT):
    from urllib.error import URLError
    import time
    for attempt in range(3):
        try:return _fetch_once(name,output)
        except (URLError,TimeoutError):
            if attempt==2:raise
            time.sleep(.5*(attempt+1))


def raw_checked(name,output=OUT):
    base=Path(output)/'raw'
    raw=(base/name).read_bytes();receipt=json.loads((base/(name+'.receipt.json')).read_text(encoding='utf-8'))
    if sha(raw)!=receipt['sha256'] or len(raw)!=receipt['bytes']:raise ValueError('Raw receipt hash mismatch')
    if receipt['url']!=URLS[name]:raise ValueError('Raw source URL mismatch')
    receipt.setdefault('path','raw/'+name)
    return raw,receipt


def checked_zip(raw,checksum,expected_name):
    match=re.fullmatch(r'([a-fA-F0-9]{64})\s+\*?([^\s]+)\s*',checksum.decode('ascii'))
    if not match or match[1].lower()!=sha(raw) or match[2]!=expected_name.removesuffix('.csv')+'.zip':
        raise ValueError('Official ZIP checksum/name mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members=archive.infolist()
        if len(members)!=1 or members[0].filename!=expected_name or members[0].file_size>4*1024*1024:
            raise ValueError('Unexpected archive member or decompression size')
        member=archive.read(members[0])
    return member


def iso(value,unit):
    import pandas as pd
    return pd.Timestamp(int(value),unit=unit,tz='UTC').isoformat()


def binance_license(output=OUT):
    from apps.api.datasets import PUBLIC_LICENSE
    raw,receipt=raw_checked('binance_data_terms.md',output)
    if sha(raw)!=PUBLIC_LICENSE['snapshot_sha256']:
        raise ValueError('Current fetched data terms differ from reviewed license; human review required')
    return {**PUBLIC_LICENSE,'retrieved_at':receipt['retrieved_at']}


def prepare_um(output=OUT):
    base=Path(output);raw,kl_receipt=raw_checked('um_klines.zip',base)
    checksum,_=raw_checked('um_klines.zip.CHECKSUM',base)
    market_raw=checked_zip(raw,checksum,'BTCUSDT-1h-2025-07.csv')
    write_atomic(base/'extracted'/'BTCUSDT-1h-2025-07.csv',market_raw)
    rows=list(csv.reader(io.StringIO(market_raw.decode('utf-8-sig'))))
    if rows and not rows[0][0].isdigit():rows=rows[1:]
    if len(rows)!=744:raise ValueError('Expected complete July hourly futures archive')
    market=[]
    for i,row in enumerate(rows):
        if len(row)!=12 or int(row[0])!=START_MS+i*3600000 or int(row[6])!=int(row[0])+3599999:
            raise ValueError('Invalid futures hourly sequence/closure')
        market.append({'date':iso(row[0],'ms'),**{k:float(row[j]) for k,j in [('open',1),('high',2),('low',3),('close',4),('volume',5)]}})
    out=io.StringIO(newline='');writer=csv.DictWriter(out,fieldnames=['date','open','high','low','close','volume']);writer.writeheader();writer.writerows(market)
    market_csv=out.getvalue().encode('utf-8')
    write_atomic(base/'prepared'/'binance-um-BTCUSDT-1h-2025-07.csv',market_csv)
    raw,f_receipt=raw_checked('um_funding.zip',base);checksum,_=raw_checked('um_funding.zip.CHECKSUM',base)
    funding_raw=checked_zip(raw,checksum,'BTCUSDT-fundingRate-2025-07.csv')
    write_atomic(base/'extracted'/'BTCUSDT-fundingRate-2025-07.csv',funding_raw)
    archive=list(csv.DictReader(io.StringIO(funding_raw.decode('utf-8-sig'))))
    api_raw,api_receipt=raw_checked('um_funding_api.json',base);api=json.loads(api_raw)
    if not isinstance(api,list) or len(api)!=93 or len(archive)!=93:raise ValueError('Incomplete July funding coverage')
    intervals={int(row['funding_interval_hours']) for row in archive}
    if intervals!={8}:raise ValueError('Unexpected historical funding interval')
    by_time={int(row['fundingTime']):row for row in api}
    if len(by_time)!=93:raise ValueError('Duplicate API settlements')
    events=[];buckets=[]
    for row in archive:
        stamp=int(row['calc_time']);remote=by_time.get(stamp)
        rate=Decimal(row['last_funding_rate'])
        if remote is None or remote.get('symbol')!='BTCUSDT' or Decimal(remote['fundingRate'])!=rate:
            raise ValueError('Official archive and API settlement/rate disagree')
        mark=Decimal(remote['markPrice'])
        if not mark.is_finite() or mark<=0:raise ValueError('Missing actual settlement mark price')
        buckets.append((stamp-START_MS)//(8*3600000))
        time=iso(stamp,'ms')
        events.append({'id':f'binance-um-funding-{stamp}','kind':'funding','event_time':time,'available_at':time,
                       'received_at':time,'source':'Binance USD-M fundingRate archive + public REST settlement mark',
                       'payload':{'rate':float(rate),'mark_price':float(mark),
                                  'reference':URLS['um_funding_api.json']+'#fundingTime='+str(stamp)}})
    if buckets!=list(range(93)):raise ValueError('Funding bucket missing, duplicated, or unordered')
    artifacts=[raw_checked(name,base)[1] for name in ('um_klines.zip','um_klines.zip.CHECKSUM','um_funding.zip','um_funding.zip.CHECKSUM','um_funding_api.json')]
    funding={'schema_version':1,'name':'Binance USD-M BTCUSDT 2025-07 真实Funding与结算mark',
             'product':'perpetual','market_dataset_id':None,'market_sha256':None,
             'coverage_start':iso(START_MS,'ms'),'coverage_end':iso(END_MS,'ms'),
             'settlement_interval_hours':8,'settlement_offset_hours':0,'settlement_tolerance_ms':60000,
             'source_kind':'binance_public_archive','source_note':'按源记录证明的8h UTC bucket逐槽完整性/唯一性核验，保留真实毫秒偏移不对齐改写；官方Funding ZIP与REST按原始毫秒时间、费率逐条核对；mark为REST实际返回；available/received=结算时刻是历史回放可得性假设，不是本机当时采集。',
             'source_artifacts':artifacts,'license':binance_license(base),
             'mark_price_basis':'binance_fapi_fundingRate.markPrice_exact_response','events':events}
    write_atomic(base/'prepared'/'binance-um-funding-2025-07-unbound.json',canonical(funding))
    evidence={'market':'USD-M perpetual','symbol':'BTCUSDT','timeframe':'1h','market_rows':len(market),
              'market_csv_sha256':sha(market_csv),'funding_events':len(events),'settlement_interval_evidence':'funding_interval_hours=8 on all 93 official archive rows',
              'settlement_time_policy':'retain original reported millisecond jitter; bucket completeness, never snap actual timestamps',
              'mark_price_basis':funding['mark_price_basis'],'artifacts':artifacts,
              'timestamp_basis':'bars published on close; funding available_at equals reported settlement is modeling assumption; retrieved_at is actual local download time'}
    write_atomic(base/'prepared'/'binance-um-evidence.json',canonical(evidence))
    return evidence


def decode_gzip_prefix(raw):
    if len(raw)>PREFIX_BYTES or not raw.startswith(b'\x1f\x8b'):raise ValueError('Invalid bounded gzip prefix')
    decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
    decoded=decoder.decompress(raw,8*1024*1024+1)
    if len(decoded)>8*1024*1024 or decoder.unconsumed_tail:raise ValueError('Decompressed prefix exceeds limit')
    # Partial archive has no final CRC; retain only complete original CSV lines.
    end=decoded.rfind(b'\n')
    if end<0:raise ValueError('No complete CSV records')
    return decoded[:end+1]


def prepare_tardis(output=OUT,seconds=60):
    base=Path(output);decoded={};artifacts=[]
    for name in ('tardis_book.gz.part','tardis_trades.gz.part'):
        raw,receipt=raw_checked(name,base);part=decode_gzip_prefix(raw)
        decoded[name]=list(csv.DictReader(io.StringIO(part.decode('utf-8'))))
        write_atomic(base/'extracted'/(name.replace('.gz.part','.prefix.csv')),part)
        artifacts.append({**receipt,'decompressed_prefix_sha256':sha(part),'decompressed_bytes':len(part),
                          'gzip_full_crc_verified':False,'range_note':'exact stored compressed prefix; not a complete day archive'})
    books=decoded['tardis_book.gz.part'];trades=decoded['tardis_trades.gz.part']
    if not books or not trades:raise ValueError('No market records in source prefix')
    start=int(books[0]['local_timestamp']);end=start+seconds*1000000
    if int(books[-1]['local_timestamp'])<end or int(trades[-1]['local_timestamp'])<end:raise ValueError('Downloaded prefixes do not cover requested common interval')
    events=[];sample_counts={}
    for kind,rows in [('book_snapshot',books),('trade',trades)]:
        used=0
        for index,row in enumerate(rows):
            local=int(row['local_timestamp']);exchange=int(row['timestamp'])
            if not start<=local<end:continue
            if row['exchange']!='binance-futures' or row['symbol']!='BTCUSDT':raise ValueError('Wrong venue/product/symbol')
            if exchange>local:raise ValueError('Exchange timestamp is ahead of collector; explicit handling required')
            if kind=='book_snapshot':
                payload={'sequence':index+1,'bids':[[float(row[f'bids[{i}].price']),float(row[f'bids[{i}].amount'])] for i in range(5)],
                         'asks':[[float(row[f'asks[{i}].price']),float(row[f'asks[{i}].amount'])] for i in range(5)]}
            else:
                if row['side'] not in {'buy','sell'}:raise ValueError('Unknown aggressor side')
                payload={'price':float(row['price']),'quantity':float(row['amount']),'aggressor':'BUYER' if row['side']=='buy' else 'SELLER'}
            events.append({'id':f'tardis-{kind}-{index}','kind':kind,'event_time':iso(exchange,'us'),'available_at':iso(local,'us'),
                           'received_at':iso(local,'us'),'source':'Tardis public 2020-09-01 Binance futures WS capture','payload':payload})
            used+=1
        sample_counts[kind]=used
    events.sort(key=lambda e:(e['available_at'],0 if e['kind']=='book_snapshot' else 1,int(e['id'].rsplit('-',1)[1])))
    if not 2<=len(events)<=20000:raise ValueError('Sample exceeds event limit')
    document={'schema_version':1,'name':'真实历史 · Tardis Binance USD-M BTCUSDT 60秒L2/逐笔',
              'product':'perpetual','source_kind':'user_import_unverified',
              'source_note':'Tardis每月首日无Key公开历史WS样本。5档快照+逐笔同一60秒窗口；local_timestamp为供应商接收时刻，不是本机历史实测；序号为源CSV行号非交易所增量序列；无Funding/Gas事件，未声明成本完整。',
              'events':events}
    if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
    from apps.api.event_data import validate_document
    normalized=validate_document(document)
    encoded=canonical(normalized)
    if len(encoded)>8*1024*1024:raise ValueError('Normalized event document exceeds 8MiB')
    write_atomic(base/'prepared'/'tardis-btcusdt-events.json',encoded)
    evidence={'event_document_sha256':sha(encoded),'event_count':len(events),'sample_counts':sample_counts,'bytes':len(encoded),
              'source_kind':'tardis_public_sample','source_status':'primary_provider_public_history_sample','product':'perpetual',
              'original_exchange':'binance-futures','original_market':'perpetual','original_symbol':'BTCUSDT','start':iso(start,'us'),'end_exclusive':iso(end,'us'),
              'sampling':'every available top-5 snapshot and trade within common fixed 60-second collector-time interval; no synthesis/interpolation',
              'timestamp_basis':{'event_time':'provider exchange timestamp','available_at':'provider local_timestamp','received_at':'provider local_timestamp, not our historical collection'},
              'sequence_basis':'snapshot sequence is original CSV zero-based row index+1; not an exchange update sequence; no delta continuity claim',
              'cost_coverage':{'funding':'not_supplied_in_this_short_sample','gas':'not_applicable_cex'},
              'license':{'status':'provider_terms_not_open_license','note':'First-of-month data publicly downloadable without key; no open redistribution license inferred; local review sample only'},
              'source_policy_url':'https://docs.tardis.dev/downloadable-csv-files/overview',
              'source_artifacts':artifacts+[raw_checked(n,base)[1] for n in ('tardis_public_sample_policy.md','tardis_csv_schema.md')],
              'limitations':['Only this fixed 60-second top-5/trade window; no full-depth or day coverage claim.',
                             'Downloaded gzip prefixes have no final gzip CRC; stored prefix SHA verifies local bytes, not the full daily archive.',
                             'Vendor local_timestamp models historical receipt; it is not our own historical live availability evidence.',
                             'No Funding settlement inside the supplied short trace; no Gas; cost coverage is not asserted complete.',
                             'Provider public access is not an open redistribution or commercial-use license.'],
              'retrieved_at':max(a['retrieved_at'] for a in artifacts)}
    write_atomic(base/'prepared'/'tardis-btcusdt-evidence.json',canonical(evidence))
    return evidence


def register_all(output=OUT):
    # Rebuild from hash-checked raw sources, never trust modified prepared JSON.
    base=Path(output);um=prepare_um(base);evidence=prepare_tardis(base)
    from apps.api import datasets, event_data, funding_data
    frame=datasets.parse_csv((base/'prepared'/'binance-um-BTCUSDT-1h-2025-07.csv').read_bytes(),'iso')
    names=('um_klines.zip','um_klines.zip.CHECKSUM','binance_data_terms.md')
    raw_files={name:raw_checked(name,base)[0] for name in names}
    artifacts=[raw_checked(name,base)[1] for name in names]
    market,created=datasets.publish(frame,name='Binance USD-M BTCUSDT 1h 2025-07（真实永续）',raw_files=raw_files,
        raw_sha=sha(canonical([{k:a[k] for k in ('path','sha256','bytes')} for a in artifacts])),
        kind='binance_public_archive',note='USD-M perpetual / futures/um；非现货。744根完整小时；600根预热后可从2025-07-26开始。',
        unit='iso',artifacts=artifacts,market='perpetual')
    funding=json.loads((base/'prepared'/'binance-um-funding-2025-07-unbound.json').read_text(encoding='utf-8'))
    funding.update(market_dataset_id=market['id'],market_sha256=market['sha256'])
    fund=funding_data.register_funding_dataset(funding)
    document=json.loads((base/'prepared'/'tardis-btcusdt-events.json').read_text(encoding='utf-8'))
    event=event_data.register_historical_event_dataset(document,evidence)
    result={'market':market,'market_created':created,'funding':fund,'event':event}
    write_atomic(base/'prepared'/'registered-sources.json',canonical(result))
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--fetch',action='store_true');parser.add_argument('--prepare',action='store_true');parser.add_argument('--register',action='store_true')
    args=parser.parse_args()
    if args.fetch:
        for name in URLS:
            item=fetch_one(name)
            print(name,item['status'],item['bytes'],item['sha256'],flush=True)
    if args.prepare:
        print(json.dumps({'um':prepare_um(),'tardis':prepare_tardis()},ensure_ascii=False,indent=2))
    if args.register:
        result=register_all();print(json.dumps({k:{'id':v['id'],'sha256':v.get('sha256')} for k,v in result.items() if isinstance(v,dict)},ensure_ascii=False,indent=2))
    if not args.fetch and not args.prepare and not args.register:parser.error('Choose --fetch, --prepare or explicit --register; never trade')


if __name__=='__main__':main()
