"""Local evidence attestation: never grant historical-source status from a POST body."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4
from .common import ROOT
from .datasets import canonical, identifier, plain

EVIDENCE_ROOT = ROOT / "data" / "event-evidence"
ARTIFACT_ROOT = ROOT / "data" / "public-history"


def validate_evidence(evidence, dataset_id):
    if not isinstance(evidence, dict) or evidence.get("dataset_id") != dataset_id:
        raise ValueError("历史事件证据未绑定当前事件版本")
    provenance = evidence.get("provenance")
    if not isinstance(provenance, dict) or len(canonical(provenance)) > 128 * 1024:
        raise ValueError("历史事件证据格式/大小无效")
    artifacts = provenance.get("source_artifacts")
    if not isinstance(artifacts, list) or not 1 <= len(artifacts) <= 30:
        raise ValueError("历史事件必须附有限原始证据文件")
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ValueError("历史文件证据格式无效")
        name = artifact.get("path")
        if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts or ":" in name:
            raise ValueError("历史证据路径必须相对 public-history 且不可越界")
        path = ARTIFACT_ROOT / name
        plain(path, ARTIFACT_ROOT)
        size = artifact.get("bytes")
        if type(size) is not int or not 0 < size <= 32 * 1024 * 1024 or path.stat().st_size != size:
            raise ValueError("历史证据文件大小不符")
        if hashlib.sha256(path.read_bytes()).hexdigest() != artifact.get("sha256"):
            raise ValueError("历史证据文件 SHA256 不符；不降级冒可信")
        if not isinstance(artifact.get("url"), str) or not artifact["url"].startswith("https://"):
            raise ValueError("历史证据须标注原始 HTTPS 来源")
    for key in ("original_market", "original_symbol", "timestamp_basis", "sampling"):
        if key not in provenance or not provenance[key]:
            raise ValueError(f"历史来源必须披露 {key}")
    if not isinstance(provenance.get("license"), dict):
        raise ValueError("历史来源必须披露许可/待核验边界")
    limits = provenance.get("limitations")
    if not isinstance(limits, list) or not limits or any(not isinstance(x, str) for x in limits):
        raise ValueError("历史来源必须披露覆盖限制")
    return evidence


def register_evidence(dataset_id, provenance):
    identifier(dataset_id)
    value = validate_evidence({"schema_version": 1, "dataset_id": dataset_id, "provenance": provenance}, dataset_id)
    encoded = canonical(value)
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_ROOT / (dataset_id + ".json")
    if path.exists():
        plain(path, EVIDENCE_ROOT)
        if path.read_bytes() != encoded:
            raise ValueError("同一事件版本已绑定不同证据；禁止覆盖")
    else:
        temporary = path.with_name("." + path.name + ".tmp-" + uuid4().hex)
        temporary.write_bytes(encoded)
        os.replace(temporary, path)
    return value


def load_evidence(dataset_id):
    path = EVIDENCE_ROOT / (identifier(dataset_id) + ".json")
    if not path.exists():
        return None
    plain(path, EVIDENCE_ROOT)
    if path.stat().st_size > 128 * 1024:
        raise ValueError("历史证据清单超限")
    raw = path.read_bytes()
    evidence = validate_evidence(json.loads(raw), dataset_id)
    if canonical(evidence) != raw:
        raise ValueError("历史证据清单非规范格式")
    return {**evidence["provenance"], "evidence_sha256": hashlib.sha256(raw).hexdigest()}
