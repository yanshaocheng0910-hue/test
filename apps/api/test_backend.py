"""Bounded tests; use temporary stores, never the normal experiment records."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from apps.api.common import ROOT, RunRequest, atomic_json, metadata, select_frame
from apps.api.main import RunManager, app


class BackendTests(unittest.TestCase):
    def test_request_rejects_invalid_values(self):
        for change in ({"fast_period": 60, "slow_period": 20}, {"capital": float("nan")},
                       {"allocation_pct": 100}, {"fee_bps": -1}, {"fast_period": True},
                       {"fee_bps": True}, {"name": "   "}, {"unexpected": "x"}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                RunRequest.model_validate(change)

    def test_data_coverage_and_exclusive_end(self):
        config = RunRequest(start="2026-08-01", end="2026-08-02")
        combined, selected = select_frame(config)
        self.assertEqual(len(selected), 24)
        self.assertEqual(len(combined), 624)
        self.assertEqual(selected.iloc[-1].date.isoformat(), "2026-08-01T23:00:00+00:00")
        with self.assertRaises(ValueError):
            select_frame(RunRequest(start="2026-07-01", end="2026-08-02"))

    def test_restart_marks_running_interrupted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            identifier = "c141b811-b53b-4c92-af0d-efaa48ee2118"
            atomic_json(root / identifier / "record.json", {"id": identifier, "status": "running"})
            manager = RunManager(root)
            record = manager.get(identifier)
            self.assertEqual(record["status"], "interrupted")
            self.assertIn("未自动恢复", record["error"])
            self.assertTrue(list((root / identifier / "history").glob("*.json")))

    def test_http_boundaries_and_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = RunManager(Path(temp))
            # Keep this HTTP test inert: queue is validated but never starts native subprocesses.
            with patch("apps.api.main.RunManager", return_value=manager), patch.object(manager, "start"):
                with TestClient(app, base_url="http://127.0.0.1:8790", client=("127.0.0.1", 59001)) as client:
                    self.assertEqual(client.get("/api/meta").status_code, 200)
                    self.assertEqual(client.get("/api/meta", headers={"Host": "evil.test:8790"}).status_code, 403)
                    self.assertEqual(client.get("/api/meta", headers={"Origin": "https://evil.test"}).status_code, 403)
                    self.assertEqual(client.post("/api/runs", json={"fast_period": 80, "slow_period": 20}).status_code, 422)
                    self.assertEqual(client.post("/api/runs", json={}, headers={"Origin": "null"}).status_code, 403)
                    self.assertEqual(client.post("/api/runs", content="{}", headers={"Content-Type": "text/plain"}).status_code, 415)
                    result = client.post("/api/runs", json={})
                    self.assertEqual(result.status_code, 202)
                    record = result.json()
                    self.assertEqual(record["status"], "queued")
                    self.assertEqual(client.get("/api/runs/" + record["id"]).json()["config"]["fee_bps"], 10)
                    self.assertEqual(len(client.get("/api/runs").json()["runs"]), 1)


if __name__ == "__main__":
    unittest.main()
