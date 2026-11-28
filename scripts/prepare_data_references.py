"""Record reviewed upstream documentation and a genuine CSV browser-QA fixture.

These are references, not registered datasets. Import must still pass the app's
preview/freeze flow. Official archive usage is research-only under its terms.
"""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import urllib.request
import zipfile

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "references/binance-public-data"
FIXTURES = ROOT / "output/data-browser-fixtures"


def fetch(url):
    with urllib.request.urlopen(url, timeout=25) as response:
        data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("reference exceeds size limit")
        return data


def main():
    REF.mkdir(parents=True, exist_ok=True)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    sources = []
    for filename in ("README.md", "TERMS_AND_CONDITIONS.md"):
        url = "https://raw.githubusercontent.com/binance/binance-public-data/master/" + filename
        target = REF / filename
        if target.exists():
            raise ValueError("Existing reference kept unchanged: " + str(target))
        data = fetch(url)
        target.write_bytes(data)
        sources.append({"path": str(target), "url": url, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                        "sha256": hashlib.sha256(data).hexdigest()})
    (REF / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf-8")

    filename = "BTCUSDT-1h-2025-07.zip"
    url = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/" + filename
    checksum = fetch(url + ".CHECKSUM")
    raw = fetch(url)
    assert hashlib.sha256(raw).hexdigest() == checksum.decode().split()[0]
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        payload = archive.read(filename.replace(".zip", ".csv"))
    frame = pd.read_csv(io.BytesIO(payload), header=None)
    canonical = pd.DataFrame({"date": pd.to_datetime(frame[0], unit="us", utc=True),
        "open": frame[1], "high": frame[2], "low": frame[3], "close": frame[4], "volume": frame[5]})
    canonical["date"] = canonical["date"].map(lambda value: value.isoformat())
    canonical.to_csv(FIXTURES / "BTC_1h_2025-07_upload.csv", index=False)
    canonical.drop(index=620).to_csv(FIXTURES / "BTC_1h_gap_REJECT.csv", index=False)
    evidence = {"purpose": "browser CSV preview/freeze QA; source claim does not auto-verify an uploaded CSV",
        "source_url": url, "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "downloaded_at": datetime.now(timezone.utc).isoformat(), "rows": len(canonical),
        "timestamp_unit_original": "us", "timestamp_unit_csv": "UTC ISO-8601", "license": "CC BY-NC-SA-4.0; research-only"}
    (FIXTURES / "source.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({"references": sources, "fixtures_directory": str(FIXTURES), "rows": len(canonical)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
