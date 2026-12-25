"""Tests for Smart Rule Editor: plain-language parser, conflicts, simulation, versioning."""

from __future__ import annotations

import pytest

from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.rule_editor import parse_natural_language_rule


def test_parse_plain_language_ptp_and_mue():
    p1 = parse_natural_language_rule(
        "Do not bill 99213 and 71046 together on the same day unless modifier 59 or XS is present for practitioner claims effective 2026-01-01"
    )
    d1 = p1["draft"]
    assert d1["edit_type"] == "CUSTOM_PTP"
    assert d1["col1_code"] == "99213"
    assert d1["col2_code"] == "71046"
    assert d1["modifier_indicator"] == 1
    assert set(d1["allowed_bypass_modifiers"]) == {"59", "XS"}
    assert d1["effective_date"] == "2026-01-01"

    p2 = parse_natural_language_rule(
        "Flag HCPCS J1745 if billed more than 4 units per day of service for hospital outpatient effective 2026-01-01"
    )
    d2 = p2["draft"]
    assert d2["edit_type"] == "CUSTOM_MUE"
    assert d2["hcpcs_code"] == "J1745"
    assert d2["mue_value"] == 4
    assert d2["adjudication_indicator"] == 2
    assert d2["setting"] == "OPH"
    assert d2["action"] == "FLAG"


def test_conflict_detection_catches_cms_contradiction_and_duplicate():
    _, _, editor, _ = build_default_app_state()
    # Contradiction: allowing mod 59 bypass when CMS enforces ModInd=0 for 99213+36415
    parsed = parse_natural_language_rule(
        "Do not bill 99213 and 36415 together unless modifier 59 is present for practitioner effective 2025-02-01"
    )
    rule = editor.build_rule_from_dict(parsed["draft"])
    conflicts = editor.detect_conflicts(rule)
    assert any(c.severity == "ERROR" and c.conflict_type == "CONTRADICTION" for c in conflicts)

    with pytest.raises(ValueError, match="ERROR conflict"):
        editor.publish_rule(rule, force=False)

    # Duplicate check
    dup_parsed = parse_natural_language_rule(
        "Disallow 99213 with 36415 unconditionally for practitioner effective 2025-02-01"
    )
    dup_rule = editor.build_rule_from_dict(dup_parsed["draft"])
    dup_conflicts = editor.detect_conflicts(dup_rule)
    assert any(c.conflict_type == "DUPLICATE" for c in dup_conflicts)


def test_simulate_publish_version_rollback_and_disable():
    _, _, editor, claims = build_default_app_state()
    parsed = parse_natural_language_rule(
        "Do not bill 99213 and 71046 together unconditionally for practitioner claims effective 2025-01-01"
    )
    v1 = editor.build_rule_from_dict(parsed["draft"])
    sim = editor.simulate_impact(v1, claims)
    assert sim["sample_lines"] == len(claims)
    assert "new_edits_count" in sim

    pub1 = editor.publish_rule(v1)
    assert pub1["version"] == 1

    # Update to v2 allowing modifier 59 bypass
    v2_dict = {**parsed["draft"], "modifier_indicator": 1, "allowed_bypass_modifiers": ["59"]}
    v2 = editor.build_rule_from_dict(v2_dict)
    pub2 = editor.publish_rule(v2)
    assert pub2["version"] == 2

    hist = editor.get_rule_history(v1.rule_id)
    assert len(hist) == 2

    # Rollback to v1 creates v3
    rb = editor.rollback_rule(v1.rule_id, target_version=1)
    assert rb["new_version"] == 3

    # Disable creates v4
    dis = editor.disable_rule(v1.rule_id)
    assert dis["version"] == 4
