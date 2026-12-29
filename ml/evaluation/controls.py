"""Single-plan controls. Run against a disposable migrated test database."""
import json
import os
import sys
import time
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from backend.api.main import app
from ml.evaluation.routes import live_output

PAGES = [
    "Solar station audit. In June the rooftop panels generated 530 kWh of electricity.",
    "Solar station audit. In July the rooftop panels generated 740 kWh of electricity.",
]
QUESTIONS = {
    "document_analyzer": "How much electricity did the rooftop panels generate in July?",
    "research": "What is the default transaction isolation level in PostgreSQL according to the PostgreSQL documentation?",
}


def score(service, result):
    if service == "document_analyzer":
        refs = result["citations"]
        return dict(correct=any("740" in q["claim"] and "kwh" in q["claim"].lower() for q in refs),
                    page=any(q["page"] == 2 for q in refs),
                    grounded=any(q["page"] == 2 and "740" in q["quote"] and q["quote"] in PAGES[1] for q in refs))
    passages = {p["passage_id"]: p for p in result["passages"]}
    refs = [q for f in result["findings"] for q in f["citations"]]
    return dict(correct="read committed" in result["summary"].lower(),
                official=any(q["url"].startswith("https://www.postgresql.org/") for q in refs),
                grounded=bool(refs) and all(q["quote"] in passages[q["passage_id"]]["text"]
                                            and q["source_id"] == passages[q["passage_id"]]["source_id"] for q in refs))


def run(out):
    live_output(out)
    if not (make_url(os.environ["DATABASE_URL"]).database or "").endswith("_test"):
        raise ValueError("Use an isolated test database")
    out.mkdir(exist_ok=True, parents=True)
    with TestClient(app) as client:
        for service, prompt in QUESTIONS.items():
            path = out / (service + ".json")
            if path.exists():
                if json.loads(path.read_text(encoding="utf8"))["status"] == "completed":
                    continue
                previous = list(out.glob(service + "-attempt*.json"))
                path.rename(out / f"{service}-attempt{len(previous)+1}.json")
            body = dict(service=service, prompt=prompt)
            if service == "document_analyzer":
                with pymupdf.open() as pdf:
                    for page in PAGES:
                        pdf.new_page().insert_text((40, 60), page)
                    upload = client.post("/api/v1/uploads", files={"file": ("audit.pdf", pdf.tobytes(), "application/pdf")})
                body.update(mode="qa", upload_id=upload.raise_for_status().json()["upload_id"])
            url = client.post("/api/v1/runs", json=body).raise_for_status().json()["run_url"]
            for _ in range(640):
                data = client.get(url).raise_for_status().json()
                if data["status"] not in ("pending", "running"):
                    break
                time.sleep(1)
            result = data["final_result"]
            checks = score(service, result) if result else {}
            record = dict(service=service, prompt=prompt, status=data["status"], checks=checks,
                          ms=data["duration_ms"], usd=data["estimated_cost_usd"], error=data["error"])
            if result:
                if service == "research":
                    record.update(provider=result["provider"], metrics=result["metrics"],
                                  summary=result["summary"], urls=[q["url"] for f in result["findings"]
                                                                 for q in f["citations"]])
                else:
                    record.update(citations=result["citations"])
            path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf8")
            print(service, data["status"], checks, flush=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]))
