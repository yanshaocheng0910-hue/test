"""Local native execution checks, without network, account keys, or persistent fake sources."""
import copy
import json
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from apps.api.common import RunRequest, atomic_json, _retry_permission
from apps.api.event_data import fixture_document, descriptor, validate_document
from apps.api.event_runner import run, read_step_permits
from apps.api.native_models import RiskGate


def execute(product="spot", document=None, **config):
    document = document or fixture_document(product)
    settings = {"fast_period": 5, "slow_period": 12, "product": product,
                "funding_mode": "event_rate" if product == "perpetual" else "not_applicable",
                "gas_mode": "event_cost" if product == "chain_spot" else "not_applicable", **config}
    with patch("apps.api.event_runner.load_event_dataset", return_value=(document, descriptor(document))):
        return run(settings, event_dataset_id=descriptor(document)["id"])


class NativeExecutionTests(unittest.TestCase):
    def test_funding_actual_native_debit_and_credit(self):
        result = execute("perpetual", sim_leverage=2)
        self.assertTrue(result["provenance"]["account_reconciled"])
        self.assertEqual(len(result["cost_events"]), 3)
        self.assertTrue(any(row["amount"] < 0 for row in result["cost_events"]))
        for row in result["cost_events"]:
            self.assertAlmostEqual(row["balance_after"] - row["balance_before"], row["account_delta"], places=7)
            self.assertAlmostEqual(row["amount"], row["position_quantity"]*row["mark_price"]*row["rate"], places=7)
        summary = result["summary"]
        self.assertAlmostEqual(summary["final_equity"], summary["cash"]+summary["unrealized_pnl"], places=7)
        self.assertNotAlmostEqual(summary["final_equity"], summary["cash"]+summary["holding_value"], places=2)

    def test_no_position_funding_is_zero(self):
        result = execute("perpetual", reject_order_every=1)
        self.assertEqual(result["summary"]["total_fills"], 0)
        self.assertEqual(result["summary"]["funding_cost"], 0)
        self.assertEqual(result["summary"]["final_equity"], 10000)

    def test_gas_is_native_balance_cost_not_only_summary(self):
        spot = execute()
        chain = execute("chain_spot")
        self.assertEqual(chain["summary"]["gas_cost"], .75)
        self.assertAlmostEqual(spot["summary"]["cash"]-chain["summary"]["cash"], .75, places=7)
        self.assertAlmostEqual(spot["summary"]["final_equity"]-chain["summary"]["final_equity"], .75, places=7)

    def test_future_cost_not_applied_to_prefix(self):
        document = fixture_document("perpetual")
        document["events"] = [e for e in document["events"] if e["available_at"] < "2026-08-01T00:01:00+00:00"]
        result = execute("perpetual", document=document)
        self.assertEqual(result["cost_events"], [])

    def test_native_partial_fill_and_cancel_rejection(self):
        partial = execute()
        self.assertTrue(any(0 < row["filled_quantity"] < row["quantity"] and row["status"] == "CANCELED" for row in partial["orders"]))
        rejected = execute(order_type="LIMIT", limit_offset_bps=-100, cancel_after_events=2, reject_cancel_every=1)
        self.assertTrue(any(e["type"] == "OrderCancelRejected" for e in rejected["order_events"]))
        self.assertEqual(rejected["summary"]["total_fills"], 0)

    def test_core_updates_untraded_equity_peak(self):
        risk = RiskGate(RunRequest(max_drawdown_limit_pct=5), Decimal(100))
        risk.observe(Decimal(120), "2026-08-01T00:00:00Z")
        approved = risk.check(intent_id="x", side="BUY", quantity=Decimal("0.1"), price=Decimal(100), cash=Decimal(110), holding=Decimal(0), timestamp="2026-08-01T01:00:00Z")
        self.assertFalse(approved)
        self.assertIn("max_drawdown_limit", risk.audit[-1]["reasons"])

    def test_research_unknown_rejects_not_zero_filled(self):
        document = fixture_document()
        document["events"] = [e for e in document["events"] if e["kind"] != "research"]
        result = execute(document=document, research_min_score=-1)
        self.assertEqual(result["summary"]["total_fills"], 0)
        self.assertTrue(result["risk_decisions"])
        self.assertIn("research_unavailable_or_below_threshold", result["risk_decisions"][0]["reasons"])

    def test_native_version_is_enforced(self):
        with patch("apps.api.event_runner.version", return_value="0.0.0"), self.assertRaises(RuntimeError):
            run({})

    def test_no_future_book_initial_valuation(self):
        document = fixture_document()
        document["events"] = document["events"][1:]
        with self.assertRaisesRegex(ValueError, "首个"):
            validate_document(document)

    def test_bad_precision_and_product_cost_rejected(self):
        document = fixture_document()
        trade = next(e for e in document["events"] if e["kind"] == "trade")
        trade["payload"]["price"] = 100.001
        with self.assertRaisesRegex(ValueError, "精度|舍入"):
            validate_document(document)
        document = fixture_document("perpetual")
        document["product"] = "spot"
        with self.assertRaises(ValueError):
            validate_document(document)
        with self.assertRaises(ValueError):
            RunRequest(product="perpetual", funding_mode="event_rate", initial_btc=.1)

    def test_atomic_replace_retries_permission_only(self):
        import apps.api.common as common
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"progress.json"
            original = common.os.replace
            count = 0
            def locked_once(src, dst):
                nonlocal count
                count += 1
                if count <= 2: raise PermissionError("transient Windows read handle")
                return original(src, dst)
            with patch.object(common.os, "replace", side_effect=locked_once):
                atomic_json(path, {"status":"completed"})
            self.assertEqual(count, 3)
            self.assertEqual(json.loads(path.read_text())["status"], "completed")
            with patch.object(common.os, "replace", side_effect=OSError("non-permission failure")), self.assertRaises(OSError):
                atomic_json(path, {"status":"wrong"})
            self.assertEqual(json.loads(path.read_text())["status"], "completed")

    def test_step_read_transient_lock_retries_and_bad_controls_fail(self):
        with patch.object(Path, "read_text", side_effect=[PermissionError("reader lock"), '{"permits":2}']) as read:
            self.assertEqual(read_step_permits("unused"), 2)
            self.assertEqual(read.call_count, 2)
        for text in ('{}', '{"permits":true}', '{"permits":-1}', '{"permits":"2"}', 'broken'):
            with patch.object(Path, "read_text", return_value=text), self.assertRaises(ValueError):
                read_step_permits("unused")
        with patch.object(Path, "read_text", side_effect=FileNotFoundError("missing")), self.assertRaises(FileNotFoundError):
            read_step_permits("unused")
        with patch.object(Path, "read_text", side_effect=PermissionError("permanent")), patch("apps.api.common.time.monotonic", side_effect=[0, 3]), self.assertRaises(PermissionError):
            read_step_permits("unused")

    def test_economic_determinism_not_random_ids(self):
        first, second = execute(), execute()
        self.assertEqual(first["summary"], second["summary"])
        self.assertEqual(first["series"], second["series"])
        self.assertEqual(first["provenance"]["adapter_sha256"], second["provenance"]["adapter_sha256"])

    def test_manual_step_stop_is_partial(self):
        with tempfile.TemporaryDirectory() as temp:
            step, stop, progress = (Path(temp)/x for x in ("step.json", "stop", "progress.json"))
            step.write_text('{"permits":2}')
            outcome = {}
            def work():
                try:
                    outcome["result"] = run({"fast_period":5,"slow_period":12}, mode="paper", step_path=step, stop_path=stop, progress_path=progress)
                except Exception as exc: outcome["error"] = exc
            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            try:
                deadline = time.monotonic()+10
                reached = False
                while time.monotonic()<deadline:
                    if progress.exists() and json.loads(_retry_permission(lambda: progress.read_text(encoding="utf8")))["cursor"] == 2:
                        reached = True
                        break
                    if "error" in outcome: break
                    time.sleep(.02)
                if not reached and "error" not in outcome:
                    raise TimeoutError("native step progress did not reach cursor 2 within 10 seconds")
            finally:
                try:
                    _retry_permission(lambda: stop.write_text("stop", encoding="utf8"))
                finally:
                    worker.join(5)
            self.assertFalse(worker.is_alive())
            if "error" in outcome: raise outcome["error"]
            self.assertEqual(outcome["result"]["execution_status"], "stopped")
            self.assertTrue(outcome["result"]["provenance"]["partial"])
            self.assertEqual(outcome["result"]["provenance"]["processed_time_groups"], 2)


if __name__ == "__main__":
    unittest.main()
