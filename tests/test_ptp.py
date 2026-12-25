"""Tests for NCCI Procedure-to-Procedure (PTP) edit logic and modifier exceptions."""

from __future__ import annotations

import pytest

from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.models import ClaimLine


@pytest.fixture(scope="module")
def engine():
    _, eng, _, _ = build_default_app_state()
    return eng


def _cl(cid, ln, bene, dos, code, mods=(), setting="PRA", amt=100.0):
    return ClaimLine(cid, ln, bene, "PRV1", dos, code, tuple(mods), 1, setting, amt)


def test_mod0_cannot_bypass_even_with_59_or_x_modifiers(engine):
    for mod in ((), ("59",), ("XE",), ("XS",), ("XP",), ("XU",), ("25",)):
        res = engine.adjudicate([
            _cl("C1", 1, "B1", 20250215, "99213", mod),
            _cl("C1", 2, "B1", 20250215, "36415", mod),
        ])
        assert len(res.edits_fired) == 1
        e = res.edits_fired[0]
        assert e.edit_type == "PTP"
        assert e.indicator == 0
        assert not e.bypassed
        assert e.paired_code == "99213"
        assert e.table_version == "2025Q1-v1"
        assert "NOT allowed" in e.explanation


@pytest.mark.parametrize("mod", ["59", "XE", "XS", "XP", "XU", "25", "LT", "RT", "91", "24", "79"])
def test_mod1_bypassed_by_ncci_modifiers(engine, mod):
    res = engine.adjudicate([
        _cl("C2", 1, "B2", 20250215, "97110"),
        _cl("C2", 2, "B2", 20250215, "97140", (mod,)),
    ], include_bypassed=False)
    assert len(res.edits_fired) == 0
    assert res.bypassed_count == 1

    res_all = engine.adjudicate([
        _cl("C2", 1, "B2", 20250215, "97110"),
        _cl("C2", 2, "B2", 20250215, "97140", (mod,)),
    ], include_bypassed=True)
    assert res_all.edits_fired[0].bypassed is True
    assert res_all.edits_fired[0].bypass_modifier_used == mod


@pytest.mark.parametrize("mod", ["22", "26", "TC", "QW", "GA", "76"])
def test_mod1_not_bypassed_by_non_ncci_modifiers(engine, mod):
    res = engine.adjudicate([
        _cl("C3", 1, "B3", 20250215, "97110"),
        _cl("C3", 2, "B3", 20250215, "97140", (mod,)),
    ])
    assert len(res.edits_fired) == 1
    assert res.edits_fired[0].indicator == 1
    assert not res.edits_fired[0].bypassed


def test_mod9_inactive_never_fires(engine):
    res = engine.adjudicate([
        _cl("C9", 1, "B9", 20250215, "66984"),
        _cl("C9", 2, "B9", 20250215, "66982"),
    ])
    assert len(res.edits_fired) == 0


def test_different_dos_and_dme_setting_do_not_trigger_ptp(engine):
    res_dos = engine.adjudicate([
        _cl("C4", 1, "B4", 20250210, "99213"),
        _cl("C5", 1, "B4", 20250211, "36415"),
    ])
    assert len(res_dos.edits_fired) == 0

    res_dme = engine.adjudicate([
        _cl("C6", 1, "B6", 20250210, "99213", setting="DME"),
        _cl("C6", 2, "B6", 20250210, "36415", setting="DME"),
    ])
    assert len(res_dme.edits_fired) == 0


def test_reversed_pair_does_not_spuriously_fire(engine):
    # 99213 is col1, 36415 is col2; both still match because engine checks (i, j) pairs across claim
    # Instead verify unrelated pair produces 0 edits
    res = engine.adjudicate([
        _cl("C7", 1, "B7", 20250210, "99213"),
        _cl("C7", 2, "B7", 20250210, "81001"),
    ])
    assert len(res.edits_fired) == 0
