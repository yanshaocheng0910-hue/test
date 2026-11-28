"""Bounded signed GET checks of the user's Spot Testnet; NEVER sends an order.

No URL overrides, redirects, proxies, automatic retry, raw response logging or account IDs.
Only a redacted receipt is persisted. This is REST connectivity, not native-node acceptance.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from local_testnet_credentials import load_credentials, NAMES

BASE = "https://testnet.binance.vision"
PUBLIC = {"/api/v3/time", "/api/v3/exchangeInfo"}
SIGNED = {"/api/v3/account", "/api/v3/openOrders"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    receipt = {"scope": "binance_spot_testnet_readonly_rest", "host": "testnet.binance.vision",
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "requests": [], "passed": False, "orders_sent": 0, "orders_canceled": 0,
        "native_node_started": False, "mainnet_accessed": False,
        "limits": "REST signatures/account reads only; not execution, stream or trading acceptance"}
    current = "local_credentials"
    credentials = {}
    try:
        credentials = load_credentials()
        if set(credentials) != set(NAMES):
            raise ValueError("missing local credentials")
        http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        clock = {}

        def get(path, params=None):
            nonlocal current
            current = path
            if path not in PUBLIC | SIGNED:
                raise ValueError("path not allowed")
            params = dict(params or {})
            headers = {"User-Agent": "Quant1-ReadOnly-Check/1"}
            if path in SIGNED:
                params.update(timestamp=clock["server"] + int((time.monotonic()-clock["local"])*1000), recvWindow=5000)
                encoded = urllib.parse.urlencode(params)
                signature = hmac.new(credentials[NAMES[1]].encode(), encoded.encode(), hashlib.sha256).hexdigest()
                query = encoded + "&signature=" + signature
                headers["X-MBX-APIKEY"] = credentials[NAMES[0]]
            else:
                query = urllib.parse.urlencode(params)
            request = urllib.request.Request(BASE+path+("?"+query if query else ""), headers=headers, method="GET")
            with http.open(request, timeout=15) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("response exceeds limit")
                payload = json.loads(raw)
                receipt["requests"].append({"method": "GET", "path": path, "http_status": response.status})
                return payload

        server = get("/api/v3/time")
        clock.update(server=int(server["serverTime"]), local=time.monotonic())
        info = get("/api/v3/exchangeInfo", {"symbol": "BTCUSDT"})
        instrument = next(x for x in info["symbols"] if x["symbol"] == "BTCUSDT")
        receipt["instrument"] = {"symbol": "BTCUSDT", "status": instrument["status"],
            "spot_allowed": instrument.get("isSpotTradingAllowed"),
            "filter_types": [x["filterType"] for x in instrument.get("filters", [])]}
        account = get("/api/v3/account")
        receipt["account"] = {"signed_read_verified": True, "account_type": account.get("accountType"),
            "can_trade_reported": account.get("canTrade"),
            "btc_balance_entry_present": any(x["asset"] == "BTC" for x in account.get("balances", [])),
            "usdt_balance_entry_present": any(x["asset"] == "USDT" for x in account.get("balances", []))}
        orders = get("/api/v3/openOrders", {"symbol": "BTCUSDT"})
        if not isinstance(orders, list):
            raise ValueError("unexpected orders shape")
        receipt["open_order_count_BTCUSDT"] = len(orders)
        receipt["passed"] = True
    except urllib.error.HTTPError as exc:
        receipt["failure"] = {"stage": current, "kind": "http_error", "http_status": exc.code}
        try:
            payload = json.loads(exc.read(8192))
            if isinstance(payload.get("code"), int):
                receipt["failure"]["exchange_error_code"] = payload["code"]
        except Exception:
            pass
        exc.close()
    except Exception as exc:
        # Never stringify network exceptions: they may include a signed URL.
        receipt["failure"] = {"stage": current, "kind": type(exc).__name__}
    finally:
        credentials.clear()
    target = Path(__file__).resolve().parents[1] / "output" / ("testnet-readonly-"+uuid.uuid4().hex[:12]+".json")
    with target.open("x", encoding="utf-8") as file:
        json.dump(receipt, file, ensure_ascii=False, indent=2)
    print(json.dumps({"receipt": str(target), **receipt}, ensure_ascii=False, indent=2))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
