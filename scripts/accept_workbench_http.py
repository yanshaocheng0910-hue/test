"""Read-only deployment checks plus rejected-input checks; creates no backtests."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8790"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path, headers=None, body=None, method=None):
    req = urllib.request.Request(BASE + path, headers=headers or {},
        data=None if body is None else json.dumps(body).encode(), method=method)
    try:
        with HTTP.open(req, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


class Assets(HTMLParser):
    paths = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("src"):
            self.paths.append(attrs["src"])
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.paths.append(attrs["href"])


def main():
    result = {"url": BASE, "checks": {}}
    before = json.loads((ROOT / "output/workbench-before-restart.json").read_text())
    after = {p.parent.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (ROOT / "data/runs").glob("*/record.json")}
    assert before == after
    result["checks"]["normal_restart_preserves_exact_records"] = True
    cases = [("/__workbench_health", {}, None, "GET"),
             ("/__workbench_shutdown", {}, None, "POST"),
             ("/api/meta", {"Host": "evil.example"}, None, "GET"),
             ("/api/meta", {"Origin": "https://evil.example"}, None, "GET")]
    for index, (path, headers, body, method) in enumerate(cases):
        status, _, _ = request(path, headers, body, method)
        assert status == 403, (path, status)
        result["checks"][f"boundary_{index}"] = status
    status, _, body = request("/api/meta")
    assert status == 200
    meta = json.loads(body)
    for label, changes in [("invalid_periods", {"fast_period": 60, "slow_period": 20}),
                           ("invalid_date_coverage", {"start": "2026-07-01"})]:
        status, _, _ = request("/api/runs", {"Content-Type": "application/json"},
                               meta["defaults"] | changes, "POST")
        assert status == 422, (label, status)
        result["checks"][label] = status
    status, _, html = request("/")
    assert status == 200
    parser = Assets()
    parser.feed(html.decode())
    result["assets"] = {}
    for path in parser.paths:
        assert path.startswith("/assets/")
        status, headers, content = request(path)
        assert status == 200 and content
        content_type = next(v for k, v in headers.items() if k.lower() == "content-type")
        assert "javascript" in content_type if path.endswith(".js") else "text/css" in content_type
        result["assets"][path] = {"content_type": content_type, "sha256": hashlib.sha256(content).hexdigest()}
    status, _, body = request("/api/runs")
    assert status == 200
    runs = json.loads(body)["runs"]
    assert set(r["id"] for r in runs) == set(before)
    result["runs"] = []
    for summary in runs:
        status, _, body = request("/api/runs/" + summary["id"])
        record = json.loads(body)
        assert status == 200 and record["status"] == "completed"
        assert record["provenance"]["engine"] == "NautilusTrader"
        assert record["provenance"]["account_reconciled"] is True
        stats = record["summary"]
        assert abs(stats["final_equity"] - stats["cash"] - stats["holding_value"]) < 0.0001
        assert len(record["fills"]) == stats["total_fills"]
        result["runs"].append({"id": record["id"], "name": record["name"], "status": record["status"],
            "series_points": len(record["series"]), "fills": len(record["fills"]),
            "open_positions": stats["open_positions"], "record_sha256": after[record["id"]]})
    destination = ROOT / "output/workbench-http-acceptance.json"
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
