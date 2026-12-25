"""Additional edge-case, temporal boundary, API error-path, and ingestion CLI tests."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ncci_engine.api import app
from ncci_engine.benchmark import (
    run_end_to_end_io_benchmark,
    run_latency_percentiles,
    run_national_scale_benchmark,
)
from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.models import ClaimLine, format_yyyymmdd, parse_yyyymmdd, quarter_label_to_idx
from ncci_engine.rule_editor import parse_natural_language_rule

ROOT = Path(__file__).resolve().parents[1]


def test_temporal_no_future_leakage_and_forward_fallback():
    _, eng, _, _ = build_default_app_state()
    # Claim dated 2024-12-15 precedes all loaded quarters (2025Q1..2026Q1) -> NO future leakage
    pre = eng.adjudicate([
        ClaimLine("PRE", 1, "B1", "P1", 20241215, "99213", (), 1, "PRA", 100),
        ClaimLine("PRE", 2, "B1", "P1", 20241215, "36415", (), 1, "PRA", 50),
    ])
    assert pre.quarters_used == []
    assert len(pre.edits_fired) == 0

    # Claim dated 2026-08-10 falls back to latest loaded quarter <= DOS (2026Q1)
    post = eng.adjudicate([
        ClaimLine("POST", 1, "B2", "P1", 20260810, "99213", (), 1, "PRA", 100),
        ClaimLine("POST", 2, "B2", "P1", 20260810, "36415", (), 1, "PRA", 50),
    ])
    assert post.quarters_used == ["2026Q1"]
    assert len(post.edits_fired) == 1


def test_exact_quarter_boundary_transitions():
    _, eng, _, _ = build_default_app_state()
    # 17000+17003 deleted end of Q2 (2025-06-30)
    last_q2 = eng.adjudicate([
        ClaimLine("B1", 1, "BX", "P1", 20250630, "17000", (), 1, "PRA", 80),
        ClaimLine("B1", 2, "BX", "P1", 20250630, "17003", (), 1, "PRA", 40),
    ])
    first_q3 = eng.adjudicate([
        ClaimLine("B2", 1, "BX", "P1", 20250701, "17000", (), 1, "PRA", 80),
        ClaimLine("B2", 2, "BX", "P1", 20250701, "17003", (), 1, "PRA", 40),
    ])
    assert len(last_q2.edits_fired) == 1 and last_q2.quarters_used == ["2025Q2"]
    assert len(first_q3.edits_fired) == 0 and first_q3.quarters_used == ["2025Q3"]


def test_models_date_parsing_edge_cases():
    assert parse_yyyymmdd("*") is None
    assert parse_yyyymmdd("") is None
    assert parse_yyyymmdd(None) is None
    assert format_yyyymmdd(None) is None
    assert parse_yyyymmdd("2026-01-15") == 20260115
    assert format_yyyymmdd(20260115) == "2026-01-15"
    with pytest.raises(ValueError):
        parse_yyyymmdd("not-a-date")
    with pytest.raises(ValueError):
        quarter_label_to_idx("2026")


def test_rule_editor_mue_conflicts_and_symmetric_pairs():
    _, _, editor, claims = build_default_app_state()

    # Looser MUE than CMS (J1745 PRA limit=8 in Q3 -> candidate=12) => ERROR
    looser = parse_natural_language_rule("Limit J1745 to max 12 units per day for practitioner effective 2025-08-01")
    c_loose = editor.detect_conflicts(editor.build_rule_from_dict(looser["draft"]))
    assert any(c.severity == "ERROR" and c.conflict_type == "THRESHOLD_MISMATCH" for c in c_loose)

    # Tighter MUE than CMS (limit=4 < 8) => INFO subsumption
    tighter = parse_natural_language_rule("Flag J1745 if more than 4 units per day for practitioner effective 2025-08-01")
    c_tight = editor.detect_conflicts(editor.build_rule_from_dict(tighter["draft"]))
    assert any(c.conflict_type == "SUBSUMPTION" for c in c_tight)

    # Reversed pair (36415 / 99213 instead of 99213 / 36415) => SYMMETRIC_PAIR warning
    rev = parse_natural_language_rule("Disallow 36415 and 99213 together unconditionally for practitioner effective 2025-08-01")
    c_rev = editor.detect_conflicts(editor.build_rule_from_dict(rev["draft"]))
    assert any(c.conflict_type == "SYMMETRIC_PAIR" for c in c_rev)

    # Publish custom MUE and confirm it fires live on adjudication
    pub = editor.publish_rule(editor.build_rule_from_dict(tighter["draft"]))
    assert pub["status"] == "PUBLISHED"
    res = editor._engine.adjudicate([ClaimLine("CM1", 1, "BC", "P1", 20250815, "J1745", (), 5, "PRA", 500)])
    assert any(e.edit_type == "CUSTOM_MUE" for e in res.edits_fired)

    # Audit log & simulation sanity
    assert len(editor.audit_log()) >= 1
    sim = editor.simulate_impact(editor.build_rule_from_dict(tighter["draft"]), claims[:200])
    assert sim["sample_lines"] == 200

    with pytest.raises(KeyError):
        editor.get_rule_history("DOES-NOT-EXIST")
    with pytest.raises(KeyError):
        editor.disable_rule("DOES-NOT-EXIST")


def test_api_full_lifecycle_and_error_paths():
    client = TestClient(app)

    # Invalid parse
    assert client.post("/api/rules/parse", json={"text": "hello world"}).status_code == 400
    assert client.post("/api/rules/parse", json={"text": ""}).status_code == 400

    # Invalid hot-reload quarter & rollback generation
    assert client.post("/api/hot-reload", json={"quarter": "1999Q1"}).status_code == 404
    assert client.post("/api/snapshot/rollback", json={"target_generation": 99999}).status_code == 404

    # Invalid adjudicate date
    assert client.post("/api/adjudicate", json={"lines": [{"hcpcs_code": "99213", "date_of_service": "BAD"}]}).status_code == 400

    # Publish -> list -> history -> rollback -> disable
    draft = client.post("/api/rules/parse", json={
        "text": "Flag 99214 and 71046 together unconditionally for practitioner effective 2026-01-01"
    }).json()["draft"]
    pub = client.post("/api/rules/publish", json=draft)
    assert pub.status_code == 200
    rid = pub.json()["rule_id"]

    assert client.get("/api/rules").status_code == 200
    assert client.get(f"/api/rules/{rid}/history").status_code == 200
    assert client.get("/api/rules/MISSING-ID/history").status_code == 404
    assert client.post(f"/api/rules/{rid}/rollback", json={"target_version": 1}).status_code == 200
    assert client.post(f"/api/rules/{rid}/rollback", json={"target_version": 99}).status_code == 400
    assert client.delete(f"/api/rules/{rid}").status_code == 200
    assert client.delete("/api/rules/MISSING-ID").status_code == 404
    assert client.get("/api/reports").status_code == 200


def test_ingest_real_cms_cli_handles_zip_csv_and_desynpuf(tmp_path: Path):
    spec = importlib.util.spec_from_file_location("ingest_real_cms", ROOT / "scripts" / "ingest_real_cms.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    in_dir = tmp_path / "raw_cms"
    out_dir = tmp_path / "out"
    in_dir.mkdir()

    # Fake official CMS PTP ZIP
    with zipfile.ZipFile(in_dir / "ccipra_2026q1.zip", "w") as zf:
        zf.writestr("ccipra.txt", "Banner\nColumn 1\tColumn 2\tEffective Date\tDeletion Date\tModifier Indicator\tPTP Edit Rationale\n99213\t36415\t20260101\t*\t0\t0\n")

    # Fake official CMS MUE CSV
    (in_dir / "mue_oph_2026q1.csv").write_text(
        "Title\nHCPCS/CPT Code,MUE Values,Adjudication Indicator,Rationale\nJ1745,6,2 DOS Policy,8\n",
        encoding="utf-8",
    )

    # Fake DE-SynPUF carrier CSV
    (in_dir / "DE1_0_Carrier_Claims_sample.csv").write_text(
        "DESYNPUF_ID,CLM_ID,CLM_FROM_DT,HCPCS_CD_1,PRF_PHYSN_NPI_1,LINE_NCH_PMT_AMT_1\n"
        "B001,C001,20090215,99213,1111111111,95.0\n",
        encoding="utf-8",
    )

    manifest = mod.ingest_directory(in_dir, out_dir, quarter="2026Q1", year_shift=17)
    assert manifest["total_ptp_rules"] == 1
    assert manifest["total_mue_rules"] == 1
    assert manifest["total_claim_lines"] == 1
    assert (out_dir / "manifest.json").exists()


def test_advanced_benchmarks_smoke():
    _, eng, _, claims = build_default_app_state()
    lat = run_latency_percentiles(eng, claims, num_trials=120)
    assert lat["p50_us"] > 0 and lat["p99_us"] >= lat["p50_us"]

    ns = run_national_scale_benchmark(ptp_count=5_000, mue_count=1_000, target_lines=50_000, seed=11)
    assert ns["passed_60s_sla"] is True
    assert ns["snapshot_memory_mb"] >= 0

    io_res = run_end_to_end_io_benchmark(eng, str(ROOT / "data" / "sample_claims_10k.csv"), repeat_factor=2)
    assert io_res["csv_lines_processed"] == 20_000
    assert io_res["passed_60s_sla_even_with_disk_io"] is True
