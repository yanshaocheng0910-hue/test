"""Immutable, product-bound settlement schedules for native perpetual BAR replay.

This registry is populated by local importers, not by an arbitrary URL or a web
request declaring itself trusted. Source authenticity remains separately stated.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from uuid import uuid4

import pandas as pd

from .common import ROOT
from .datasets import canonical, plain, UNKNOWN_LICENSE
from .event_data import finite, utc_ns

FUNDING_ROOT = ROOT / "data" / "funding-datasets"
LIMIT = 8 * 1024 * 1024


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("Funding 数据或行情绑定 ID 无效")
    return value


def validate_document(document):
    allowed = {"schema_version", "name", "product", "market_dataset_id", "market_sha256",
               "coverage_start", "coverage_end", "settlement_interval_hours", "settlement_offset_hours",
               "source_kind", "source_note", "source_artifacts", "license", "mark_price_basis", "events", "settlement_tolerance_ms"}
    if not isinstance(document, dict) or set(document) - allowed:
        raise ValueError("Funding 文档字段无效")
    if document.get("schema_version", 1) != 1 or document.get("product") != "perpetual":
        raise ValueError("Funding 版本须为 1 且仅适用 perpetual")
    for key in ("market_dataset_id", "market_sha256"):
        _identifier(document.get(key))
    for key, maximum in (("name", 80), ("source_note", 2000), ("mark_price_basis", 2000), ("source_kind", 100)):
        if not isinstance(document.get(key), str) or not 1 <= len(document[key].strip()) <= maximum:
            raise ValueError(f"Funding {key} 必须明确提供")
    start, end = (utc_ns(document.get(k)) for k in ("coverage_start", "coverage_end"))
    if not start < end or end - start > 366 * 86400 * 10**9:
        raise ValueError("Funding 覆盖范围无效或超过一年")
    interval = document.get("settlement_interval_hours")
    offset = document.get("settlement_offset_hours", 0)
    if type(interval) is not int or interval < 1 or interval > 24 or 24 % interval:
        raise ValueError("须提供可核对的固定 UTC 结算周期；变周期源须另行适配，不能猜测")
    if type(offset) is not int or not 0 <= offset < interval:
        raise ValueError("Funding UTC 结算偏移无效")
    tolerance = document.get("settlement_tolerance_ms", 60000)
    if type(tolerance) is not int or not 0 <= tolerance <= 60000:
        raise ValueError("Funding 实际结算延迟容差须为 0..60000 ms")
    period, anchor = interval * 3600 * 10**9, offset * 3600 * 10**9
    first = ((start - anchor + period - 1) // period) * period + anchor
    expected = list(range(first, end, period))
    events = document.get("events")
    if not isinstance(events, list) or not 1 <= len(events) <= 20000 or len(events) != len(expected):
        raise ValueError("Funding 结算条数不完整；禁止将缺失费率当作 0")
    ids = set()
    for event, stamp in zip(events, expected):
        if not isinstance(event, dict) or set(event) != {"id", "kind", "event_time", "available_at", "received_at", "source", "payload"}:
            raise ValueError("Funding 事件须含固定七个字段")
        if event["kind"] != "funding" or not isinstance(event["id"], str) or not 1 <= len(event["id"]) <= 100 or event["id"] in ids:
            raise ValueError("Funding 事件类型/ID 无效或重复")
        ids.add(event["id"])
        actual = utc_ns(event["event_time"])
        if not stamp <= actual <= stamp + tolerance * 10**6 or actual >= end or utc_ns(event["available_at"]) != actual or utc_ns(event["received_at"]) > actual:
            raise ValueError("Funding 时间与完整 UTC 结算网格不符；不能延后费率套用持仓")
        if not isinstance(event["source"], str) or not 1 <= len(event["source"]) <= 120:
            raise ValueError("Funding 来源必填")
        payload = event["payload"]
        if not isinstance(payload, dict) or set(payload) != {"rate", "mark_price", "reference"}:
            raise ValueError("Funding payload 须为 rate/mark_price/reference")
        finite(payload["rate"], -0.1, 0.1)
        finite(payload["mark_price"], 0.00000001, 1000000)
        if not isinstance(payload["reference"], str) or not 1 <= len(payload["reference"]) <= 500:
            raise ValueError("Funding 结算引用必填")
    artifacts = document.get("source_artifacts", [])
    if not isinstance(artifacts, list) or len(artifacts) > 100 or any(not isinstance(a, dict) for a in artifacts):
        raise ValueError("Funding 原始证据清单无效")
    license_info = document.get("license", UNKNOWN_LICENSE)
    if not isinstance(license_info, dict):
        raise ValueError("Funding 使用许可字段无效")
    result = {**document, "schema_version": 1, "settlement_offset_hours": offset, "settlement_tolerance_ms": tolerance,
              "source_artifacts": artifacts, "license": license_info}
    if len(canonical(result)) > LIMIT:
        raise ValueError("Funding 快照超过 8 MiB")
    return result


def descriptor(document):
    sha = hashlib.sha256(canonical(document)).hexdigest()
    return {**{k: v for k, v in document.items() if k != "events"},
            "id": sha, "sha256": sha, "events_count": len(document["events"]),
            "source_status": "declared_source_with_frozen_artifacts",
            "coverage_status": "complete_declared_schedule", "validation_status": "valid", "errors": [],
            "limitations": ["完整性仅针对所声明 UTC 结算周期和区间；费用取决于提供的标记价口径，不承诺复原真实结算。"]}


def register_funding_dataset(document):
    value = validate_document(document)
    from .datasets import load_dataset
    _, market = load_dataset(value["market_dataset_id"])
    if market.get("product", "spot") != "perpetual" or market["sha256"] != value["market_sha256"]:
        raise ValueError("Funding 必须绑定实际永续行情及正确内容指纹，不能复用现货价格")
    item = descriptor(value)
    FUNDING_ROOT.mkdir(parents=True, exist_ok=True)
    path = FUNDING_ROOT / (item["id"] + ".json")
    if path.exists():
        load_funding_dataset(item["id"])
    else:
        temp = path.with_name("." + path.name + ".tmp-" + uuid4().hex)
        temp.write_bytes(canonical(value))
        os.replace(temp, path)
    return item


def load_funding_dataset(identifier):
    path = FUNDING_ROOT / (_identifier(identifier) + ".json")
    plain(path, FUNDING_ROOT)
    if path.stat().st_size > LIMIT:
        raise ValueError("Funding 快照过大")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != identifier:
        raise ValueError("Funding 数据内容指纹不符")
    document = validate_document(json.loads(raw))
    if canonical(document) != raw:
        raise ValueError("Funding 快照非规范格式")
    return document, descriptor(document)


def select_funding_events(config, market_descriptor):
    document, item = load_funding_dataset(config.funding_dataset_id)
    if config.product != "perpetual" or market_descriptor.get("product", "spot") != "perpetual":
        raise ValueError("Funding 不能套用现货行情")
    if document["market_dataset_id"] != market_descriptor["id"] or document["market_sha256"] != market_descriptor["sha256"]:
        raise ValueError("Funding 与本次永续行情版本不匹配")
    start, end = (pd.Timestamp(str(value), tz="UTC").value for value in (config.start, config.end))
    if start < utc_ns(document["coverage_start"]) or end > utc_ns(document["coverage_end"]):
        raise ValueError("Funding 未完整覆盖请求区间；不能将缺失结算当零费用")
    events = [e for e in document["events"] if start <= utc_ns(e["event_time"]) < end]
    if not events:
        raise ValueError("回测区间内没有已登记 Funding 结算")
    return events, {**item, "selected_events_count": len(events), "selected_start": str(config.start), "selected_end": str(config.end)}


def list_funding_sources():
    result = []
    for path in sorted(FUNDING_ROOT.glob("*.json")) if FUNDING_ROOT.exists() else []:
        try:
            result.append(load_funding_dataset(path.stem)[1])
        except (ValueError, OSError, TypeError, KeyError) as exc:
            result.append({"id": path.stem, "name": "无效 Funding 版本", "product": "perpetual",
                           "validation_status": "invalid", "errors": [str(exc)[:300]], "source_status": "unverified"})
    return result
