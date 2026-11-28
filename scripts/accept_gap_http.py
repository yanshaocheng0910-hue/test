"""Read-only record/export verification plus rejected invalid run submissions.

No external account, connection or order is ever started by this script.
"""
from pathlib import Path
import base64, hashlib, io, json, sys, zipfile
import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8790"
FAST = "bbbbd6a0-6afe-4899-b301-5cdb63a45f04"
EVENT = "255f6549-b45c-4737-a283-2f84ddac1196"
RUN = "fa3e9da0-2660-404c-adec-a1bc562d8e9b"


def main():
    report = {"scope":"Actual local API after browser-created simulation records; no external trading", "records":[], "negative_checks":[]}
    with httpx.Client(base_url=BASE, trust_env=False, timeout=30) as client:
        def get(path):
            response=client.get(path);response.raise_for_status();return response.json()
        sources=get("/api/funding-sources")["funding_sources"]
        assert len(sources)>=1 and any(x.get("events_count")==93 for x in sources)
        for identifier in (FAST,EVENT):
            record=get("/api/environments/"+identifier)
            assert record["status"]=="completed" and record["result"]["provenance"]["account_reconciled"] is True
            result=record["result"]
            package=get("/api/environments/"+identifier+"/export-package")
            raw=base64.b64decode(package["data"],validate=True)
            assert hashlib.sha256(raw).hexdigest()==package["sha256"]
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                restored=json.loads(archive.read("environment.json"))
                assert restored==record
                assert "fills.csv" in archive.namelist()
                if identifier==FAST:
                    assert len(result["cost_events"])==18 and "cost_events.csv" in archive.namelist()
                    assert result["provenance"]["funding_dataset_id"]==sources[0]["id"]
                    assert result["initialization"]["filled_quantity"]==0.01
                else:
                    assert result["provenance"]["source_kind"]=="public_historical_trace"
                    assert result["provenance"]["source_evidence_sha256"]
            report["records"].append(dict(id=identifier,status=record["status"],summary=result["summary"],zip_sha256=package["sha256"]))
        laboratory=get("/api/runs/"+RUN)
        assert laboratory["status"]=="completed" and len(laboratory["cost_events"])==18
        assert laboratory["dataset_snapshot"]["funding"]["id"]==laboratory["provenance"]["funding_dataset_id"]
        report["laboratory"]={"id":RUN,"status":laboratory["status"],"summary":laboratory["summary"]}
        before_ids={r["id"] for r in get("/api/runs")["runs"]}
        for name,changes in (("missing Funding",{"funding_dataset_id":None}),
                             ("missing source",{"funding_dataset_id":"f"*64}),
                             ("wrong market product",{"dataset_id":"cb31363bf0c19d35af2695aba05858bff28009d4c684bc9f7ccb6bba6cf8be49"})):
            response=client.post("/api/runs",json={**laboratory["config"],**changes})
            assert response.status_code==422,(name,response.status_code,response.text)
            report["negative_checks"].append({"case":name,"status":response.status_code,"detail":response.json()["detail"]})
        assert before_ids=={r["id"] for r in get("/api/runs")["runs"]}
        all_env=get("/api/environments")["environments"]
        external=[r for r in all_env if r["mode"] in ("testnet","small_live","live")]
        assert all(len(r["attempts"])==0 for r in external)
        report["external_attempts"]=0
        previous=json.loads((ROOT/"output/gap-existing-records-before.json").read_text(encoding="utf-8"))
        changed=[name for name,sha in previous["files"].items() if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=sha]
        assert not changed,changed
        report["unchanged_previous_record_files"]=len(previous["files"])
    path=ROOT/"output/gap-http-acceptance.json"
    if path.exists():
        raise RuntimeError("Refuse to overwrite existing acceptance evidence")
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"report":str(path),"records":len(report["records"])+1,"external_attempts":0,"old_files_unchanged":report["unchanged_previous_record_files"]},ensure_ascii=False))


if __name__=="__main__":main()
