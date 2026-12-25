"""Tests for NCCI Medically Unlikely Edit (MUE) MAI 1, 2, 3 and quarterly revisions."""

from __future__ import annotations

import pytest

from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.models import ClaimLine


@pytest.fixture(scope="module")
def engine():
    _, eng, _, _ = build_default_app_state()
    return eng


def _cl(cid, ln, bene, dos, code, units=1, setting="PRA", amt=100.0):
    return ClaimLine(cid, ln, bene, "PRV1", dos, code, (), units, setting, amt)


def test_mai1_line_edit_allows_split_lines_within_limit(engine):
    # 99213 MAI=1 limit=1 per line: 2 separate lines with 1 unit each PASS
    res = engine.adjudicate([
        _cl("M1", 1, "B1", 20250210, "99213", units=1),
        _cl("M1", 2, "B1", 20250210, "99213", units=1),
    ])
    assert len(res.edits_fired) == 0

    # Single line with 2 units FAILS MAI=1
    res_fail = engine.adjudicate([_cl("M2", 1, "B1", 20250210, "99213", units=2, amt=260.0)])
    assert len(res_fail.edits_fired) == 1
    assert res_fail.edits_fired[0].indicator == 1
    assert res_fail.edits_fired[0].allowed_units == 1
    assert res_fail.edits_fired[0].estimated_impact == 130.0


def test_mai2_dos_policy_catches_split_lines_and_quarterly_revision(engine):
    # J1745 PRA: limit=10 in Q1, limit=8 in Q3
    res_q1 = engine.adjudicate([
        _cl("M3", 1, "B2", 20250210, "J1745", units=5),
        _cl("M3", 2, "B2", 20250210, "J1745", units=4),
    ])
    assert len(res_q1.edits_fired) == 0  # 9 <= 10

    res_q3 = engine.adjudicate([
        _cl("M4", 1, "B2", 20250810, "J1745", units=5, amt=500.0),
        _cl("M4", 2, "B2", 20250810, "J1745", units=4, amt=400.0),
    ])
    assert len(res_q3.edits_fired) == 1  # 9 > 8 in Q3!
    assert res_q3.edits_fired[0].indicator == 2
    assert "Policy absolute cap" in res_q3.edits_fired[0].explanation
    assert res_q3.edits_fired[0].table_version == "2025Q3-v1"


def test_mai3_clinical_edit_respects_q4_revision(engine):
    # 97110 PRA MAI=3: 4 in Q1-Q3, 3 in Q4
    res_q3 = engine.adjudicate([
        _cl("M5", 1, "B3", 20250815, "97110", units=2),
        _cl("M5", 2, "B3", 20250815, "97110", units=2),
    ])
    assert len(res_q3.edits_fired) == 0  # 4 <= 4

    res_q4 = engine.adjudicate([
        _cl("M6", 1, "B3", 20251015, "97110", units=2, amt=90.0),
        _cl("M6", 2, "B3", 20251015, "97110", units=2, amt=90.0),
    ])
    assert len(res_q4.edits_fired) == 1  # 4 > 3 in Q4!
    assert res_q4.edits_fired[0].indicator == 3
    assert "Clinical edit" in res_q4.edits_fired[0].explanation


def test_dme_and_oph_mue_isolation(engine):
    # J1745 OPH limit revised to 6 in 2026Q1 while PRA stays 8
    res_pra = engine.adjudicate([_cl("MP", 1, "B4", 20260115, "J1745", units=7, setting="PRA")])
    res_oph = engine.adjudicate([_cl("MO", 1, "B4", 20260115, "J1745", units=7, setting="OPH")])
    assert len(res_pra.edits_fired) == 0
    assert len(res_oph.edits_fired) == 1

    # DME A4253 limit revised 3 -> 2 in Q3
    res_dme_q1 = engine.adjudicate([_cl("MD1", 1, "B5", 20250201, "A4253", units=3, setting="DME")])
    res_dme_q3 = engine.adjudicate([_cl("MD2", 1, "B5", 20250801, "A4253", units=3, setting="DME")])
    assert len(res_dme_q1.edits_fired) == 0
    assert len(res_dme_q3.edits_fired) == 1
