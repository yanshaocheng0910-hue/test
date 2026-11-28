"""Isolated funding provenance / causal schedule boundary tests; no network."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd

from . import funding_data as f, event_data as e, historical_evidence as h, environments
from .common import RunRequest
from .datasets import canonical


def document():
    events = []
    for i, hour in enumerate((0, 8, 16)):
        stamp = f"2025-07-26T{hour:02}:00:00.007Z"
        events.append(dict(id=f"unit-{i}", kind="funding", event_time=stamp, available_at=stamp,
                           received_at=stamp, source="explicit-unit-test-not-market",
                           payload=dict(rate=(0.0001 if i != 1 else -0.0002), mark_price=107096.82611594, reference="unit")))
    return dict(schema_version=1, name="explicit unit test", product="perpetual", market_dataset_id="a"*64,
                market_sha256="b"*64, coverage_start="2025-07-26T00:00:00Z", coverage_end="2025-07-27T00:00:00Z",
                settlement_interval_hours=8, source_kind="unit_test", source_note="synthetic unit input",
                mark_price_basis="unit supplied high precision mark", events=events)


class FundingRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patch = patch.object(f, "FUNDING_ROOT", self.root / "funding")
        self.patch.start()
        self.market = dict(id="a"*64, sha256="b"*64, product="perpetual")

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def register(self, doc=None):
        with patch("apps.api.datasets.load_dataset", return_value=(None, self.market)):
            return f.register_funding_dataset(doc or document())

    def test_realistic_millisecond_settlement_and_precise_mark_preserved(self):
        item = self.register()
        doc, description = f.load_funding_dataset(item["id"])
        self.assertEqual(doc["events"][0]["event_time"], "2025-07-26T00:00:00.007Z")
        self.assertEqual(doc["events"][0]["payload"]["mark_price"], 107096.82611594)
        self.assertEqual(description["coverage_status"], "complete_declared_schedule")

    def test_missing_duplicate_reordered_or_late_settlement_rejected(self):
        cases = []
        d = document(); d["events"].pop(); cases.append(d)
        d = document(); d["events"][1] = copy.deepcopy(d["events"][0]); d["events"][1]["id"] = "other"; cases.append(d)
        d = document(); d["events"].reverse(); cases.append(d)
        d = document()
        for key in ("event_time", "available_at", "received_at"): d["events"][0][key] = "2025-07-26T00:01:01Z"
        cases.append(d)
        for case in cases:
            with self.assertRaises(ValueError): f.validate_document(case)

    def test_no_future_received_time_or_nonfinite_number(self):
        d = document(); d["events"][0]["received_at"] = "2025-07-26T00:00:01Z"
        with self.assertRaises(ValueError): f.validate_document(d)
        for value in (float("nan"), float("inf"), True):
            d = document(); d["events"][0]["payload"]["rate"] = value
            with self.assertRaises(ValueError): f.validate_document(d)

    def test_zero_rates_must_still_be_explicit_and_kept(self):
        d = document()
        for event in d["events"]: event["payload"]["rate"] = 0
        self.assertEqual(len(f.validate_document(d)["events"]), 3)

    def test_source_binding_and_selected_coverage(self):
        item = self.register()
        config = RunRequest(product="perpetual", funding_mode="event_rate", funding_dataset_id=item["id"],
                            dataset_id=self.market["id"], start="2025-07-26", end="2025-07-27")
        events, _ = f.select_funding_events(config, self.market)
        self.assertEqual(len(events), 3)
        for market in ({**self.market,"id":"c"*64}, {**self.market,"sha256":"c"*64}, {**self.market,"product":"spot"}):
            with self.assertRaises(ValueError): f.select_funding_events(config, market)
        config.end = pd.Timestamp("2025-07-28").date()
        with self.assertRaises(ValueError): f.select_funding_events(config, self.market)

    def test_mutated_bytes_fail_closed_and_list_invalid(self):
        item = self.register()
        path = f.FUNDING_ROOT / (item["id"]+".json")
        path.write_bytes(path.read_bytes()+b" ")
        with self.assertRaises(ValueError): f.load_funding_dataset(item["id"])
        self.assertEqual(f.list_funding_sources()[0]["validation_status"], "invalid")

    def test_spot_cannot_be_registered_as_perpetual_by_funding_metadata(self):
        self.market["product"] = "spot"
        with self.assertRaises(ValueError): self.register()

    def test_fast_preflight_binding_and_funding_snapshot(self):
        item = self.register()
        frame = pd.DataFrame({"x":[1]})
        frame.attrs["dataset"] = {**self.market, "source_kind":"unit_test"}
        config = environments.EnvironmentConfig(name="unit", mode="fast_backtest", run=RunRequest(
            product="perpetual", funding_mode="event_rate", dataset_id=self.market["id"],
            funding_dataset_id=item["id"], start="2025-07-26", end="2025-07-27"))
        with patch.object(environments, "select_frame", return_value=(frame, frame)):
            inspection = environments.preflight(config)
            self.assertTrue(inspection["ready"], inspection)
            self.assertEqual(inspection["dataset_snapshot"]["funding"]["sha256"], item["id"])
            config.run.funding_dataset_id = None
            self.assertFalse(environments.preflight(config)["ready"])


class HistoricalEvidenceTests(unittest.TestCase):
    def test_upload_cannot_self_assert_verified_provenance(self):
        d = e.fixture_document()
        d["source_kind"] = "public_historical_trace"
        self.assertEqual(e.validate_document(d)["source_kind"], "user_import_unverified")
        d["provenance"] = {"source_status":"verified"}
        with self.assertRaises(ValueError): e.validate_document(d)

    def test_local_attestation_requires_matching_files_and_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); artifact_root = root / "raw"; artifact_root.mkdir()
            raw = b"explicit synthetic unit evidence"; (artifact_root/"test.txt").write_bytes(raw)
            provenance = dict(source_artifacts=[dict(path="test.txt", bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), url="https://example.com/unit", retrieved_at="2025-01-01")],
                              original_market="spot", original_symbol="BTCUSDT", timestamp_basis="unit", sampling="unit",
                              license={"id":"unverified"}, limitations=["Unit, not real history"])
            with patch.object(h,"EVIDENCE_ROOT",root/"proof"), patch.object(h,"ARTIFACT_ROOT",artifact_root):
                h.register_evidence("a"*64, provenance)
                self.assertIsNotNone(h.load_evidence("a"*64))
                self.assertIsNone(h.load_evidence("b"*64))
                with self.assertRaises(ValueError): h.register_evidence("a"*64,{**provenance,"sampling":"changed"})
                (artifact_root/"test.txt").write_bytes(b"tampered")
                with self.assertRaises(ValueError): h.load_evidence("a"*64)


if __name__ == "__main__": unittest.main()
