"""End-to-end tests for FastAPI REST endpoints and golden evaluation accuracy."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ncci_engine.api import app
from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.evaluator import evaluate_golden_suite

GOLD_PATH = Path(__file__).resolve().parents[1] / "data" / "golden_test_cases.json"


def test_golden_suite_perfect_precision_and_recall():
    _, eng, _, _ = build_default_app_state()
    report = evaluate_golden_suite(eng, GOLD_PATH)
    assert report["total_cases"] >= 100
    assert report["overall"]["precision"] == 1.0, report["mismatches"]
    assert report["overall"]["recall"] == 1.0, report["mismatches"]
    assert report["overall"]["f1"] == 1.0, report["mismatches"]
    assert report["temporal_version_accuracy"]["accuracy"] == 1.0


def test_api_endpoints_end_to_end():
    client = TestClient(app)

    r_hp = client.get("/api/health")
    assert r_hp.status_code == 200
    assert r_hp.json()["status"] == "ok"

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "ClaimShield" in r_ui.text
    assert "NEXALIENS" in r_ui.text

    r_adj = client.post("/api/adjudicate", json={
        "lines": [
            {"claim_id": "API1", "line_num": 1, "bene_id": "B1", "date_of_service": "2025-02-15", "hcpcs_code": "99213", "units": 1, "setting": "PRA"},
            {"claim_id": "API1", "line_num": 2, "bene_id": "B1", "date_of_service": "2025-02-15", "hcpcs_code": "36415", "modifiers": ["59"], "units": 1, "setting": "PRA"},
        ],
        "include_bypassed": True,
    })
    assert r_adj.status_code == 200
    assert r_adj.json()["edits_count"] == 1

    r_q = client.get("/api/quarters")
    assert r_q.status_code == 200
    assert len(r_q.json()["quarters"]) == 5

    r_parse = client.post("/api/rules/parse", json={
        "text": "Flag 99214 and 93000 together unless modifier 25 is present for practitioner effective 2026-01-01"
    })
    assert r_parse.status_code == 200
    draft = r_parse.json()["draft"]

    r_sim = client.post("/api/rules/simulate", json=draft)
    assert r_sim.status_code == 200
    assert "recommendation" in r_sim.json()

    r_rel = client.post("/api/hot-reload", json={"quarter": "2026Q1", "reason": "API test"})
    assert r_rel.status_code == 200
    assert r_rel.json()["reader_downtime_ms"] == 0.0
