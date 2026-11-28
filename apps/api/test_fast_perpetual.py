"""Isolated real-native fast perpetual and startup-position acceptance tests."""
import copy
import hashlib
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from apps.api import funding_data, native_runner
from apps.api.common import RunRequest
from apps.api.datasets import canonical
from apps.api.event_data import fixture_document, descriptor as event_descriptor
from apps.api.event_runner import run as event_run


MARKET = {"id":"a"*64, "sha256":"b"*64, "manifest_sha256":"c"*64,
          "product":"perpetual", "source_kind":"fixture", "source_status":"fixture",
          "source_note":"explicit synthetic unit fixture, not real history", "license":{}}


def frames(prices=None):
    prices = [100.0]*624 if prices is None else [100.0]*600+prices
    dates = pd.date_range("2026-07-07T00:00:00Z", periods=len(prices), freq="1h")
    frame = pd.DataFrame({"date":dates,"open":prices,"high":[x+1 for x in prices],
        "low":[x-1 for x in prices],"close":prices,"volume":100.0})
    selected = frame.iloc[600:].copy()
    frame.attrs["dataset"] = MARKET.copy()
    selected.attrs["dataset"] = MARKET.copy()
    return frame, selected


def funding_document():
    events = []
    for hour, rate, mark in ((0,.001,100.12345678),(8,.001,105.12345678),(16,-.0005,99.87654321)):
        stamp = f"2026-08-01T{hour:02}:00:00Z"
        events.append({"id":f"fund-{hour}","kind":"funding","event_time":stamp,
            "available_at":stamp,"received_at":stamp,"source":"explicit_fixture",
            "payload":{"rate":rate,"mark_price":mark,"reference":"synthetic fixture, not source evidence"}})
    return {"schema_version":1,"name":"test fixture","product":"perpetual",
        "market_dataset_id":MARKET["id"],"market_sha256":MARKET["sha256"],
        "coverage_start":"2026-08-01T00:00:00Z","coverage_end":"2026-08-02T00:00:00Z",
        "settlement_interval_hours":8,"settlement_offset_hours":0,"source_kind":"fixture",
        "source_note":"explicit test-only fixture","source_artifacts":[],"license":{},
        "mark_price_basis":"synthetic eight-decimal mark to test accounting, not real market", "events":events}


@contextmanager
def isolated(document=None, market_frames=None):
    document = funding_document() if document is None else document
    try: document = funding_data.validate_document(document)
    except ValueError: pass  # Intentionally malformed fixtures exercise the loader.
    raw = canonical(document)
    identifier = hashlib.sha256(raw).hexdigest()
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp)/(identifier+".json")).write_bytes(raw)
        with patch.object(funding_data,"FUNDING_ROOT",Path(temp)), patch("apps.api.fast_perpetual.select_frame",return_value=market_frames or frames()):
            yield identifier


def config(identifier, **changes):
    return {"dataset_id":MARKET["id"],"funding_dataset_id":identifier,"start":"2026-08-01","end":"2026-08-02",
        "product":"perpetual","funding_mode":"event_rate","fast_period":2,"slow_period":3,
        "initial_btc":1.0,"initial_position_mode":"native_market_at_start",**changes}


class FastPerpetualTests(unittest.TestCase):
    def test_real_initial_order_fees_funding_and_margin_equity(self):
        with isolated() as identifier:
            result = native_runner.run(config(identifier))
        init = result["initialization"]
        self.assertEqual(init["status"],"FILLED")
        self.assertEqual(init["filled_quantity"],1)
        self.assertEqual(result["orders"][0]["purpose"],"INITIALIZATION")
        self.assertEqual(result["initial_holdings"]["BTC"],0)
        self.assertEqual(result["summary"]["initial_equity"],10000)
        self.assertEqual(result["cost_events"][0]["amount"],0)
        self.assertAlmostEqual(result["cost_events"][1]["amount"],.10512346,places=8)
        self.assertAlmostEqual(result["cost_events"][2]["amount"],-.04993827,places=8)
        self.assertEqual(result["summary"]["total_orders"],1)
        self.assertGreater(result["summary"]["fees"],0)
        self.assertAlmostEqual(result["summary"]["final_equity"],10000-result["summary"]["fees"]-result["summary"]["funding_cost"],places=7)
        self.assertEqual(result["provenance"]["funding_dataset_id"],identifier)
        self.assertEqual(result["provenance"]["funding_data_sha256"],identifier)
        self.assertTrue(result["provenance"]["account_reconciled"])

    def test_slippage_changes_native_bootstrap_price_and_account(self):
        with isolated() as identifier:
            plain = native_runner.run(config(identifier))
            slipped = native_runner.run(config(identifier,slippage_bps=10))
        self.assertGreater(slipped["fills"][0]["price"],plain["fills"][0]["price"])
        self.assertLess(slipped["summary"]["final_equity"],plain["summary"]["final_equity"])
        self.assertAlmostEqual(slipped["summary"]["final_equity"],slipped["summary"]["cash"]+slipped["summary"]["unrealized_pnl"],places=7)

    def test_millisecond_settlement_and_future_mark_are_causal(self):
        document = funding_document()
        for event in document["events"]:
            stamp = (pd.Timestamp(event["event_time"])+pd.Timedelta(milliseconds=7)).isoformat()
            event.update(event_time=stamp,available_at=stamp,received_at=stamp)
        with isolated(document) as identifier:
            original = native_runner.run(config(identifier))
        self.assertGreater(original["cost_events"][0]["amount"],0)  # Native startup at +1ns precedes actual +7ms settlement.
        for event in original["cost_events"]:
            self.assertEqual(pd.Timestamp(event["available_at"]),pd.Timestamp(event["applied_at"]))
        changed = copy.deepcopy(document)
        changed["events"][-1]["payload"]["mark_price"] = 300.12345678
        with isolated(changed) as identifier:
            altered = native_runner.run(config(identifier))
        cutoff = pd.Timestamp("2026-08-01T16:00:00.007Z")
        self.assertEqual([p for p in original["series"] if pd.Timestamp(p["time"])<cutoff],
                         [p for p in altered["series"] if pd.Timestamp(p["time"])<cutoff])
        self.assertNotEqual(original["summary"]["funding_cost"],altered["summary"]["funding_cost"])

    def test_zero_position_still_records_known_zero_settlements(self):
        with isolated() as identifier:
            result = native_runner.run(config(identifier,initial_btc=0,initial_position_mode="none"))
        self.assertEqual(result["summary"]["total_fills"],0)
        self.assertEqual(len(result["cost_events"]),3)
        self.assertEqual(result["summary"]["funding_cost"],0)
        self.assertEqual(result["summary"]["final_equity"],10000)

    def test_missing_settlement_not_replaced_by_zero(self):
        document = funding_document()
        document["events"].pop(1)
        with isolated(document) as identifier, self.assertRaises(ValueError):
            native_runner.run(config(identifier))

    def test_exclusive_end_has_no_new_orders_or_fills_and_latency_uses_clock(self):
        values=[100,100,100,90,90,100,110,110,100,90,90,100,110,110,100,90,90,100,110,110,110,90,90,150]
        with isolated(market_frames=frames(values)) as identifier:
            result=native_runner.run(config(identifier,initial_btc=0,initial_position_mode="none",order_latency_ms=1500))
        end=pd.Timestamp("2026-08-02T00:00:00Z")
        self.assertTrue(result["fills"])
        self.assertTrue(all(pd.Timestamp(f["time"])<end for f in result["fills"]))
        for fill in result["fills"]:
            self.assertGreaterEqual(pd.Timestamp(fill["time"])-pd.Timestamp(fill["decision_time"]),pd.Timedelta(milliseconds=1500))
        self.assertEqual(pd.Timestamp(result["provenance"]["actual_end"]),end)

    def test_wrong_market_hash_and_product_rejected(self):
        document = funding_document()
        document["market_sha256"] = "d"*64
        with isolated(document) as identifier, self.assertRaises(ValueError):
            native_runner.run(config(identifier))
        data = frames()
        data[1].attrs["dataset"] = {**MARKET,"product":"spot"}
        with isolated(market_frames=data) as identifier, self.assertRaises(ValueError):
            native_runner.run(config(identifier))

    def test_short_coverage_and_tampered_bytes_fail(self):
        with isolated() as identifier, self.assertRaises(ValueError):
            native_runner.run(config(identifier,end="2026-08-03"))
        with isolated() as identifier:
            path = funding_data.FUNDING_ROOT/(identifier+".json")
            path.write_bytes(path.read_bytes()+b" ")
            with self.assertRaises(ValueError):native_runner.run(config(identifier))

    def test_initial_order_requires_explicit_mode_and_risk_budget(self):
        with self.assertRaises(ValueError):RunRequest(product="perpetual",funding_mode="event_rate",initial_btc=1)
        with isolated() as identifier, self.assertRaises(ValueError):
            native_runner.run(config(identifier,max_order_notional=50))

    def test_initial_market_order_reused_in_event_mode(self):
        document = fixture_document("perpetual")
        with patch("apps.api.event_runner.load_event_dataset",return_value=(document,event_descriptor(document))):
            result = event_run({"product":"perpetual","funding_mode":"event_rate",
                "initial_btc":2.0,"initial_position_mode":"native_market_at_start","fast_period":5,"slow_period":12},
                event_dataset_id=event_descriptor(document)["id"])
        self.assertEqual(result["initialization"]["requested_quantity"],2)
        self.assertEqual(result["initialization"]["status"],"CANCELED")
        self.assertEqual(result["initialization"]["filled_quantity"],1.2)
        self.assertEqual(result["summary"]["initial_equity"],10000)
        self.assertTrue(result["provenance"]["account_reconciled"])


if __name__ == "__main__":unittest.main()
