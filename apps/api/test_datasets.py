"""Isolated data-intake regression tests; no external HTTP or normal run writes."""
import hashlib
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from apps.api import datasets as d
from apps.api.common import RunRequest, atomic_json
from apps.api.main import app, RunManager


def sample(unit="iso", bump=0):
    rows = ["date,open,high,low,close,volume"]
    for i, stamp in enumerate(pd.date_range("2025-07-01", periods=744, freq="h", tz="UTC")):
        ts = stamp.isoformat() if unit == "iso" else str(stamp.value // (1_000_000 if unit == "ms" else 1000))
        p = 100 + (i % 20) + bump
        rows.append(f"{ts},{p},{p+1},{p-1},{p},100")
    return "\ufeff" + "\r\n".join(rows) + "\r\n"


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.patches = [patch.object(d, name, root / name) for name in ("DATASETS_ROOT", "PREVIEWS_ROOT", "JOBS_ROOT")]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def test_units_raw_binding_and_idempotency(self):
        for unit in ("iso", "ms", "us"):
            csv = sample(unit)
            preview = d.preview_csv(d.CSVRequest(csv=csv, time_unit=unit, source_note="本机夹具"))
            self.assertTrue(preview["valid"])
            self.assertEqual(preview["raw_sha256"], hashlib.sha256(csv.encode()).hexdigest())
            self.assertEqual(preview["rows"], 744)
            self.assertEqual(preview["sample"][0]["date"], "2025-07-01T00:00:00+00:00")
            request = d.FreezeRequest(preview_id=preview["id"], preview_sha256=preview["preview_sha256"])
            result = d.freeze_csv(request)
            self.assertTrue(result["created"])
            self.assertEqual(result["dataset"]["source_status"], "unverified")
            self.assertEqual(d.freeze_csv(request)["dataset"]["id"], result["dataset"]["id"])
            self.assertFalse(d.freeze_csv(request)["created"])
            self.assertEqual((d.DATASETS_ROOT/result["dataset"]["id"]/"original.csv").read_bytes(), csv.encode())
            with self.assertRaises(ValueError):
                d.freeze_csv(d.FreezeRequest(preview_id=preview["id"], preview_sha256="0"*64))

    def test_rejects_bad_csv_without_publication(self):
        original = sample()
        lines = original.splitlines()
        bad = ["\n".join(lines[:100]+lines[101:]), "\n".join(lines[:100]+[lines[99]]+lines[100:]),
               original.replace(",100,101,99,100,100", ",100,101,99,Infinity,100", 1),
               original.replace(",100,101,99,100,100", ",100.001,101,99,100,100", 1),
               original.replace("+00:00", ""), "date,open,high,low,close,volume\n"]
        for value in bad:
            with self.subTest(csv=value[:100]):
                self.assertFalse(d.preview_csv(d.CSVRequest(csv=value))["valid"])
        self.assertFalse(d.DATASETS_ROOT.exists())
        with self.assertRaises(ValueError):
            d.preview_csv(d.CSVRequest(csv="\ud800"))

    def test_tamper_invalidates_only_affected_snapshot(self):
        preview = d.preview_csv(d.CSVRequest(csv=sample()))
        result = d.freeze_csv(d.FreezeRequest(preview_id=preview["id"], preview_sha256=preview["preview_sha256"]))
        path = d.DATASETS_ROOT/result["dataset"]["id"]/"original.csv"
        path.write_bytes(path.read_bytes()+b"\n")
        with self.assertRaises(ValueError):
            d.load_dataset(result["dataset"]["id"])
        values = {x["id"]:x for x in d.list_datasets()}
        self.assertEqual(values[d.DATASET_ID]["validation_status"], "valid")
        self.assertEqual(values[result["dataset"]["id"]]["validation_status"], "invalid")

    def test_archive_checksum_and_path_limits(self):
        name = "BTCUSDT-1h-2025-07.zip"
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("../evil.csv", "hello")
        raw = stream.getvalue()
        checksum = f"{d.digest(raw)}  {name}\n".encode()
        with self.assertRaises(ValueError):
            d.decode_archive(raw, checksum, "2025-07")
        with self.assertRaises(ValueError):
            d.decode_archive(raw, b"0"*64+b"  "+name.encode(), "2025-07")
        for values in (("2025-01", "2026-01"), ("2025-10", "2025-07"), ("not-url", "2025-07")):
            with self.assertRaises(ValueError):
                d.months_between(*values)
        with self.assertRaises(ValueError):
            d.fetch_public("https://localhost/x", limit=100, deadline=1, stopping=threading.Event())

    def test_restart_does_not_resume_download(self):
        for status in ("queued", "running"):
            from uuid import uuid4
            job_id = str(uuid4())
            atomic_json(d.JOBS_ROOT/job_id/"job.json", {"id":job_id,"status":status,"created_at":"2025-01-01"})
        manager = d.DatasetJobs()
        self.assertTrue(all(job["status"]=="interrupted" for job in manager.list()))
        self.assertIsNone(manager.worker)

    def test_http_preview_freeze_limits_and_selected_run(self):
        manager = RunManager(Path(self.temp.name)/"runs")
        with patch("apps.api.main.RunManager", return_value=manager), patch.object(manager,"start"):
            with TestClient(app,base_url="http://127.0.0.1:8790",client=("127.0.0.1",59011)) as client:
                self.assertEqual(client.post("/api/runs",content=b"x"*17000,headers={"Content-Type":"application/json"}).status_code,413)
                self.assertEqual(client.post("/api/datasets/preview-csv",content=b"x"*(3*1024*1024+1),headers={"Content-Type":"application/json"}).status_code,413)
                response=client.post("/api/datasets/preview-csv",json={"csv":sample(),"time_unit":"iso"})
                self.assertEqual(response.status_code,200)
                preview=response.json()
                response=client.post("/api/datasets/freeze-csv",json={"preview_id":preview["id"],"preview_sha256":preview["preview_sha256"]})
                self.assertEqual(response.status_code,200)
                dataset=response.json()["dataset"]
                response=client.post("/api/runs",json={"dataset_id":dataset["id"],"start":"2025-07-26","end":"2025-08-01"})
                self.assertEqual(response.status_code,202)
                self.assertEqual(response.json()["dataset_snapshot"]["data_sha256"],dataset["sha256"])
                self.assertEqual(client.get("/api/datasets").status_code,200)
                self.assertEqual(client.post("/api/datasets/preview-csv",json={"csv":sample()},headers={"Origin":"https://evil.test"}).status_code,403)


if __name__ == "__main__":
    unittest.main()
