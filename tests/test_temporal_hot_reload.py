"""Tests for quarter-aware temporal correctness, rollback, and concurrent hot reload."""

from __future__ import annotations

from pathlib import Path

from ncci_engine.benchmark import run_hot_reload_stress_test
from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.data_loader import load_mue_file, load_ptp_file
from ncci_engine.models import ClaimLine

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "ncci_tables"


def test_q1_claim_always_uses_q1_after_q3_and_q4_loaded():
    _, eng, _, _ = build_default_app_state()
    # 29881+29880 flipped ModInd 1 -> 0 starting 2025Q3
    q1_res = eng.adjudicate([
        ClaimLine("Q1", 1, "B1", "P1", 20250215, "29881", (), 1, "PRA", 400),
        ClaimLine("Q1", 2, "B1", "P1", 20250215, "29880", ("59",), 1, "PRA", 300),
    ])
    q3_res = eng.adjudicate([
        ClaimLine("Q3", 1, "B1", "P1", 20250815, "29881", (), 1, "PRA", 400),
        ClaimLine("Q3", 2, "B1", "P1", 20250815, "29880", ("59",), 1, "PRA", 300),
    ])
    assert len(q1_res.edits_fired) == 0 and q1_res.bypassed_count == 1
    assert q1_res.quarters_used == ["2025Q1"]
    assert len(q3_res.edits_fired) == 1 and q3_res.edits_fired[0].indicator == 0
    assert q3_res.quarters_used == ["2025Q3"]


def test_snapshot_rollback_restores_previous_generation():
    reg, eng, _, _ = build_default_app_state()
    gen_before = reg.snapshot().generation
    ptp_q3 = load_ptp_file(DATA_DIR / "ptp_2025Q3.csv", quarter="2025Q3")
    mue_q3 = load_mue_file(DATA_DIR / "mue_2025Q3.csv", quarter="2025Q3")
    ev = reg.hot_reload_quarter("2025Q3", ptp_q3, mue_q3, version="2025Q3-canary")
    assert ev["generation"] == gen_before + 1
    rb = reg.rollback_to_generation(gen_before)
    assert rb["restored_from_generation"] == gen_before
    q_meta = {q["quarter"]: q["version"] for q in reg.list_quarters()}
    assert q_meta["2025Q3"] == "2025Q3-v1"


def test_concurrent_hot_reload_zero_downtime_and_zero_drops():
    _, eng, _, _ = build_default_app_state()
    ptp_q2 = load_ptp_file(DATA_DIR / "ptp_2025Q2.csv", quarter="2025Q2")
    mue_q2 = load_mue_file(DATA_DIR / "mue_2025Q2.csv", quarter="2025Q2")
    ptp_q3 = load_ptp_file(DATA_DIR / "ptp_2025Q3.csv", quarter="2025Q3")
    mue_q3 = load_mue_file(DATA_DIR / "mue_2025Q3.csv", quarter="2025Q3")

    res = run_hot_reload_stress_test(
        eng,
        num_readers=4,
        duration_seconds=1.2,
        ptp_q2_rules=ptp_q2,
        mue_q2_rules=mue_q2,
        ptp_q3_rules=ptp_q3,
        mue_q3_rules=mue_q3,
    )
    assert res["passed"] is True
    assert res["dropped_claims"] == 0
    assert res["exceptions"] == 0
    assert res["temporal_mismatches"] == 0
    assert res["downtime_ms"] == 0.0
    assert res["reloads_performed"] >= 3
    assert res["total_claims_processed"] > 100
