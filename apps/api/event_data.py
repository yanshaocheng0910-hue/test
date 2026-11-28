"""Versioned event inputs; fixture identity is explicit and never a real source claim."""
from __future__ import annotations
import hashlib,json,math,re
from decimal import Decimal
from pathlib import Path
import pandas as pd
from .common import ROOT
from .datasets import canonical,validate_frame,plain

EVENTS_ROOT=ROOT/"data"/"event-datasets"
KINDS={"book_snapshot","book_delta","trade","bar","research","funding","gas"}
PRIORITY={"book_snapshot":0,"book_delta":0,"trade":1,"bar":1,"research":2,"funding":3,"gas":3}


def utc_ns(value):
    if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|\+00:00)",value):
        raise ValueError("事件时间须为显式 UTC ISO")
    result=pd.Timestamp(value)
    if result>pd.Timestamp.now(tz="UTC"):raise ValueError("事件时间不能在未来")
    return int(result.value)


def finite(value,minimum=None,maximum=None):
    if isinstance(value,bool) or not isinstance(value,(float,int)) or not math.isfinite(value):raise ValueError("事件数值须有限")
    if minimum is not None and value<minimum or maximum is not None and value>maximum:raise ValueError("事件数值越界")
    return value


def validate_document(document,fixture=False):
    if not isinstance(document,dict) or set(document)-{"name","source_note","events","source_kind","schema_version","product"}:raise ValueError("事件文档字段无效")
    product=document.get("product","spot")
    if product not in {"spot","perpetual","chain_spot"}:raise ValueError("事件产品须spot/perpetual/chain_spot")
    name=document.get("name","")
    note=document.get("source_note","")
    if not isinstance(name,str) or not 1<=len(name.strip())<=80 or not isinstance(note,str) or len(note)>500:raise ValueError("事件数据名称/备注无效")
    events=document.get("events")
    if not isinstance(events,list) or not 2<=len(events)<=20000:raise ValueError("事件数量须为2..20000")
    normalized=[];ids=set()
    for index,event in enumerate(events):
        if not isinstance(event,dict) or set(event)!={"id","kind","event_time","available_at","received_at","source","payload"}:raise ValueError("事件必须含固定七个字段")
        eid=event["id"];kind=event["kind"];payload=event["payload"]
        if not isinstance(eid,str) or not 1<=len(eid)<=100 or eid in ids:raise ValueError("事件ID重复/无效")
        if kind not in KINDS or not isinstance(payload,dict):raise ValueError("事件类型/payload无效")
        if not isinstance(event["source"],str) or not 1<=len(event["source"])<=120:raise ValueError("事件来源必须显式提供")
        stamps=[utc_ns(event[key]) for key in ("event_time","available_at","received_at")]
        if stamps[1]<stamps[0] or stamps[1]<stamps[2]:raise ValueError("available_at 不得早于 event_time / received_at")
        ids.add(eid)
        if kind=="book_snapshot":
            if set(payload)!={"sequence","bids","asks"}:raise ValueError("盘口快照字段无效")
            for side in ("bids","asks"):
                levels=payload[side]
                if not isinstance(levels,list) or not 1<=len(levels)<=50:raise ValueError("每侧盘口须1..50档")
                for level in levels:
                    if not isinstance(level,list) or len(level)!=2:raise ValueError("盘口档位格式错误")
                    finite(level[0],0.01,1000000);finite(level[1],0.000001,1000000000)
                prices=[x[0] for x in levels]
                if prices!=sorted(set(prices),reverse=side=="bids"):raise ValueError("盘口档位重复/乱序")
            if payload["bids"][0][0]>=payload["asks"][0][0]:raise ValueError("盘口交叉/锁盘")
        elif kind=="book_delta":
            if set(payload)!={"sequence","side","price","quantity"} or payload["side"] not in {"BUY","SELL"}:raise ValueError("盘口增量字段无效")
            finite(payload["price"],0.01,1000000);finite(payload["quantity"],0,1000000000)
        elif kind=="trade":
            if set(payload)!={"price","quantity","aggressor"} or payload["aggressor"] not in {"BUYER","SELLER","NO_AGGRESSOR"}:raise ValueError("成交事件字段无效")
            finite(payload["price"],0.01,1000000);finite(payload["quantity"],0.000001,1000000000)
        elif kind=="bar":
            if set(payload)!={"open_time","open","high","low","close","volume"}:raise ValueError("K线事件字段无效")
            opened=utc_ns(payload["open_time"])
            if opened+3600*10**9>stamps[1]:raise ValueError("不能回放未完成K线")
            for key in ("open","high","low","close"):finite(payload[key],0.01,1000000)
            finite(payload["volume"],0,1000000000)
            if payload["low"]>min(payload["open"],payload["close"]) or payload["high"]<max(payload["open"],payload["close"]):raise ValueError("OHLC区间无效")
        elif kind=="funding":
            if product!="perpetual" or set(payload)!={"rate","mark_price","reference"}:raise ValueError("Funding只适用perpetual，须rate/mark_price/reference")
            finite(payload["rate"],-0.1,0.1);finite(payload["mark_price"],0.01,1000000)
            if stamps[0]!=stamps[1]:raise ValueError("Funding结算事件event_time必须等于available_at，避免用延后持仓冒充结算仓位")
            if not isinstance(payload["reference"],str) or not 1<=len(payload["reference"])<=500:raise ValueError("Funding引用必填")
        elif kind=="gas":
            if product!="chain_spot" or set(payload)!={"amount","currency","reference"} or payload["currency"]!="USDT":raise ValueError("Gas只适用chain_spot，须显式USDT折算成本")
            finite(payload["amount"],0,1000000)
            if not isinstance(payload["reference"],str) or not 1<=len(payload["reference"])<=500:raise ValueError("Gas折算来源必填")
        else:
            if set(payload)!={"category","score","reference","confidence"} or payload["category"] not in {"chain","social","prediction","structured_signal"}:raise ValueError("研究事件字段无效")
            finite(payload["score"],-1,1);finite(payload["confidence"],0,1)
            if not isinstance(payload["reference"],str) or len(payload["reference"])>500:raise ValueError("研究引用无效")
        price_values=[];quantity_values=[]
        if kind=="book_snapshot":
            price_values=[x[0] for side in ("bids","asks") for x in payload[side]]
            quantity_values=[x[1] for side in ("bids","asks") for x in payload[side]]
        elif kind in {"book_delta","trade"}:price_values=[payload["price"]];quantity_values=[payload["quantity"]]
        elif kind=="bar":price_values=[payload[k] for k in ("open","high","low","close")];quantity_values=[payload["volume"]]
        elif kind=="funding":price_values=[payload["mark_price"]]
        for value,step in [(v,Decimal(".01")) for v in price_values]+[(v,Decimal(".000001")) for v in quantity_values]:
            # Binary-float noise <=1e-12 is tolerated, not meaningful fractional ticks.
            decimal=Decimal(str(value))
            if abs(decimal-decimal.quantize(step))>Decimal("0.000000000001"):raise ValueError("原生模拟规格价格2位/数量6位，拒绝隐式舍入")
        if kind.startswith("book_"):
            if isinstance(payload["sequence"],bool) or not isinstance(payload["sequence"],int) or not 0<=payload["sequence"]<2**53:raise ValueError("盘口序列无效")
        normalized.append({**event,"_input_index":index,"_available_ns":stamps[1]})
    normalized.sort(key=lambda e:(e["_available_ns"],PRIORITY[e["kind"]],e["_input_index"]))
    if normalized[0]["kind"]!="book_snapshot":raise ValueError("首个可得事件必须为有效盘口快照，禁止用未来快照初始化估值")
    sequence=None
    for event in normalized:
        if event["kind"]=="book_snapshot":sequence=event["payload"]["sequence"]
        if event["kind"]=="book_delta":
            if sequence is None or event["payload"]["sequence"]!=sequence+1:raise ValueError("盘口序列缺口；拒绝回放，不伪造重同步")
            sequence+=1
        event.pop("_available_ns");event.pop("_input_index")
    if not any(e["kind"]=="book_snapshot" for e in normalized):raise ValueError("高精度事件回放必须含有效盘口快照，不用K线伪装深度")
    result={"schema_version":1,"name":name.strip(),"source_note":note,"source_kind":"fixture" if fixture else "user_import_unverified","product":product,"events":normalized}
    canonical(result)
    return result


def descriptor(document):
    raw=canonical(document);events=document["events"]
    result = {"id":hashlib.sha256(raw).hexdigest(),"name":document["name"],"source_kind":document["source_kind"],"source_note":document["source_note"],
        "sha256":hashlib.sha256(raw).hexdigest(),"events_count":len(events),"start":events[0]["available_at"],"end":events[-1]["available_at"],
        "kinds":sorted({e["kind"] for e in events}),"product":document["product"],"is_fixture":document["source_kind"]=="fixture","validation_status":"valid",
        "limitations":["fixture为显式构造验证数据；用户导入来源未核验，不宣称真实历史","L2聚合深度不证明真实排队位置；available_at为所提供证据/假设，不自动变成实测"]}
    from .historical_evidence import load_evidence
    evidence = load_evidence(result["id"])
    result["source_status"] = "synthetic_fixture" if result["is_fixture"] else "unverified"
    if evidence:
        result.update(source_kind="public_historical_trace", source_status="source_artifact_verified",
                      provenance=evidence, source_artifacts=evidence["source_artifacts"],
                      license=evidence["license"], limitations=evidence["limitations"])
    return result


def register_historical_event_dataset(document, provenance):
    # No HTTP endpoint exposes this evidence attestation. POST bodies continue
    # through register_event_dataset and cannot self-assert verified status.
    normalized = validate_document(document)
    product = normalized["product"]
    if provenance.get("original_market") != product or provenance.get("original_symbol") != "BTCUSDT":
        raise ValueError("历史事件原始产品/标的必须与本模拟规格一致")
    item = register_event_dataset(document)
    from .historical_evidence import register_evidence
    register_evidence(item["id"], provenance)
    return load_event_dataset(item["id"])[1]


def fixture_document(product="spot"):
    start=pd.Timestamp("2026-08-01T00:00:00Z");events=[];sequence=0
    def add(kind,payload,t):
        stamp=(start+pd.Timedelta(seconds=t)).isoformat()
        events.append({"id":f"fixture-{len(events)}","kind":kind,"event_time":stamp,"available_at":stamp,"received_at":stamp,"source":"explicit_synthetic_fixture","payload":payload})
    for i in range(240):
        price=round(100+5*math.sin(i/12),2)
        if i%5==0:
            sequence+=1
            add("book_snapshot",{"sequence":sequence,"bids":[[round(price-.02-j*.05,2),0.2+j*.2] for j in range(3)],"asks":[[round(price+.02+j*.05,2),0.2+j*.2] for j in range(3)]},i)
        add("trade",{"price":price,"quantity":0.05,"aggressor":"BUYER" if i%2 else "SELLER"},i)
        if i%20==0:
            for category in ("chain","social","prediction"):
                add("research",{"category":category,"score":round(math.sin(i/20),3),"reference":"fixture-only-not-real-evidence","confidence":0.5},i)
    if product=="perpetual":
        for t,rate in ((80,0.001),(160,-0.0005),(230,0.001)):
            add("funding",{"rate":rate,"mark_price":round(100+5*math.sin(t/12),2),"reference":"fixture-explicit-scheduled-funding-not-real"},t)
    if product=="chain_spot":
        for t in (80,160,230):add("gas",{"amount":0.25,"currency":"USDT","reference":"fixture-explicit-USDT-conversion-not-real-chain-gas"},t)
    return validate_document({"name":"原生盘口/研究事件验证夹具（非真实行情）"+("" if product=="spot" else " / "+product),"source_note":"确定性构造的L2快照、逐笔、链上/社交/预测研究事件；仅验证代码，非真实历史市场","product":product,"events":events},fixture=True)


def register_event_dataset(document):
    normalized=validate_document(document);item=descriptor(normalized)
    EVENTS_ROOT.mkdir(parents=True,exist_ok=True)
    path=EVENTS_ROOT/(item["id"]+".json")
    if not path.exists():
        import os
        from uuid import uuid4
        temp=path.with_name('.'+path.name+'.tmp-'+uuid4().hex);temp.write_bytes(canonical(normalized));os.replace(temp,path)
    else:load_event_dataset(item["id"])
    return item


def load_event_dataset(identifier):
    if not isinstance(identifier,str) or not re.fullmatch("[a-f0-9]{64}",identifier):raise ValueError("事件数据ID无效")
    for product in ("spot","perpetual","chain_spot"):
        fixture=fixture_document(product)
        if identifier==descriptor(fixture)["id"]:return fixture,descriptor(fixture)
    path=EVENTS_ROOT/(identifier+".json");plain(path,EVENTS_ROOT)
    if path.stat().st_size>8*1024*1024:raise ValueError("事件快照超过8MiB")
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=identifier:raise ValueError("事件数据指纹不符")
    document=validate_document(json.loads(raw))
    if canonical(document)!=raw:raise ValueError("事件快照非规范格式")
    return document,descriptor(document)


def list_event_sources():
    items=[descriptor(fixture_document(product)) for product in ("spot","perpetual","chain_spot")]
    if EVENTS_ROOT.exists():
        for path in sorted(EVENTS_ROOT.glob("*.json")):
            try:items.append(load_event_dataset(path.stem)[1])
            except Exception as exc:items.append({"id":path.stem,"name":"无效事件数据","validation_status":"invalid","error":str(exc)[:300],"errors":[str(exc)[:300]],"is_fixture":False,"kinds":[],"limitations":["快照无效，不可运行"],"product":"unknown","source_kind":"unknown","source_note":"校验失败","sha256":None,"events_count":0,"start":None,"end":None})
    return items
