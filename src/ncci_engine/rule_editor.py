"""Smart Rule Creator & Editor with plain-language authoring, conflict detection,
version control/diffing, and pre-deployment dry-run impact simulation.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

from .engine import NCCIRulesEngine
from .models import (
    BYPASS_MODIFIERS,
    ClaimLine,
    CustomRule,
    RuleConflict,
    RuleVersionEntry,
    SettingType,
    format_yyyymmdd,
    parse_yyyymmdd,
)
from .temporal_store import TemporalTableRegistry

# CPT/HCPCS code token pattern: 5 alphanumeric chars (e.g. 99213, 36415, J1745, G0438, E0601)
_CODE_RE = re.compile(r"\b([0-9]{5}|[A-Za-z][0-9]{4}|[0-9]{4}[A-Za-z])\b")
_DATE_RE = re.compile(r"\b(20\d{2}[-/](?:0[1-9]|1[0-2])[-/](?:0[1-9]|[12]\d|3[01])|20\d{6})\b")
_UNITS_RE = re.compile(r"\b(?:more\s+than|over|exceed(?:s|ing)?|max(?:imum)?|limit(?:\s+of)?|at\s+most|cap(?:\s+at)?)\s+(\d+)\s*unit", re.IGNORECASE)
_UNITS_ALT_RE = re.compile(r"\b(\d+)\s+unit(?:s)?\s+(?:per|a|each)\s+(?:day|dos|line|claim)", re.IGNORECASE)
_MOD_TOKEN_RE = re.compile(r"\b(?:modifier(?:s)?|mod(?:s)?)\s+([A-Za-z0-9,\s/&]+?)(?:\s+(?:is|are|for|effective|from|on|until|in|when|if|and\s+effective)\b|$|\.)", re.IGNORECASE)


def _detect_setting(text: str) -> SettingType:
    low = text.lower()
    if any(k in low for k in ("dme", "durable medical", "supplier", "equipment")):
        return "DME"
    if any(k in low for k in ("outpatient", "hospital", "oph", "facility")):
        return "OPH"
    return "PRA"


def _detect_action(text: str) -> Literal["DENY", "REVIEW", "FLAG"]:
    low = text.lower()
    if any(k in low for k in ("review", "audit", "manual", "hold", "pend")):
        return "REVIEW"
    if any(k in low for k in ("flag", "warn", "alert", "monitor")):
        return "FLAG"
    return "DENY"


def _extract_modifiers(text: str) -> list[str]:
    mods: list[str] = []
    for match in _MOD_TOKEN_RE.finditer(text):
        chunk = match.group(1).upper()
        for tok in re.split(r"[\s,/&]+|\bOR\b|\bAND\b", chunk):
            t = tok.strip()
            if t in BYPASS_MODIFIERS and t not in mods:
                mods.append(t)
    # Fallback explicit scan for known modifiers preceded by "mod " or standalone like "XE"
    if not mods:
        for tok in re.findall(r"\b(XE|XS|XP|XU|59|25|24|57|58|78|79|91|LT|RT)\b", text.upper()):
            if tok not in mods and "MOD" in text.upper():
                mods.append(tok)
    return mods


def parse_natural_language_rule(
    text: str,
    rule_id: str | None = None,
    author: str = "analyst",
    default_effective: int = 20260101,
) -> dict[str, Any]:
    """Deterministically parse a plain-English coding edit into a structured draft rule.

    Examples supported:
      - "Do not bill 97110 and 97140 together on the same day unless modifier 59 or XS is present for practitioner claims effective 2026-01-01"
      - "Disallow 99213 with 36415 unconditionally for outpatient effective 2026-04-01"
      - "Flag HCPCS J1745 if billed more than 5 units per day of service for hospital outpatient effective 2026-01-01"
      - "Limit E0601 to max 1 unit per line for DME effective 2026-01-01"
    """
    raw = text.strip()
    if not raw:
        raise ValueError("Rule text cannot be empty")

    codes = [c.upper() for c in _CODE_RE.findall(raw)]
    dates = _DATE_RE.findall(raw)
    eff_date = parse_yyyymmdd(dates[0]) if dates else default_effective
    del_date = parse_yyyymmdd(dates[1]) if len(dates) >= 2 else None
    assert eff_date is not None

    setting = _detect_setting(raw)
    action = _detect_action(raw)
    low = raw.lower()

    # Check if MUE rule (single code + unit limit)
    units_match = _UNITS_RE.search(raw) or _UNITS_ALT_RE.search(raw)
    is_mue = bool(units_match) or (
        "mue" in low or "unit" in low
    ) and len(set(codes)) == 1

    confidence = 0.6
    warnings: list[str] = []

    if is_mue and codes:
        mue_val = int(units_match.group(1)) if units_match else 1
        if "clinical" in low:
            mai = 3
        elif any(k in low for k in ("per day", "same day", "date of service", "dos", "daily")):
            mai = 2
        else:
            mai = 1
        code = codes[0]
        rid = rule_id or f"CUST-MUE-{setting}-{code}"
        confidence = 0.94 if units_match else 0.72
        if not units_match:
            warnings.append("No explicit unit threshold found; defaulted to 1 unit.")
        draft = {
            "rule_id": rid,
            "edit_type": "CUSTOM_MUE",
            "name": f"Custom MUE: {code} max {mue_val} unit(s) ({'DOS' if mai >= 2 else 'Line'})",
            "description": raw,
            "setting": setting,
            "effective_date": format_yyyymmdd(eff_date),
            "deletion_date": format_yyyymmdd(del_date),
            "action": action,
            "hcpcs_code": code,
            "mue_value": mue_val,
            "adjudication_indicator": mai,
            "col1_code": None,
            "col2_code": None,
            "modifier_indicator": 0,
            "allowed_bypass_modifiers": [],
            "raw_text": raw,
            "author": author,
        }
        return {"draft": draft, "confidence": confidence, "warnings": warnings, "parser": "deterministic-ast-v1"}

    # PTP pair rule
    unique_codes: list[str] = []
    for c in codes:
        if c not in unique_codes:
            unique_codes.append(c)

    if len(unique_codes) < 2:
        raise ValueError(
            "Could not parse rule. Provide either two 5-char CPT/HCPCS codes for a PTP edit "
            "(e.g., 'Do not bill 97110 and 97140 together...') or one code with a unit limit "
            "for an MUE edit (e.g., 'Flag J1745 if more than 5 units per day...')."
        )

    col1, col2 = unique_codes[0], unique_codes[1]
    if setting == "DME":
        warnings.append("CMS NCCI PTP edits apply to Practitioner (PRA) and Hospital Outpatient (OPH); switched setting to PRA.")
        setting = "PRA"

    bypass_mods = _extract_modifiers(raw)
    unconditional = any(k in low for k in ("unconditional", "never", "no modifier", "cannot bypass", "hard deny", "without exception"))
    if unconditional:
        mod_ind = 0
        bypass_mods = []
        confidence = 0.96
    elif bypass_mods or any(k in low for k in ("unless", "except", "allow bypass", "modifier")):
        mod_ind = 1
        if not bypass_mods:
            bypass_mods = ["59", "XE", "XS", "XP", "XU"]
            warnings.append("Bypass requested without specific modifiers; defaulted to NCCI-X/59 modifiers.")
            confidence = 0.85
        else:
            confidence = 0.95
    else:
        mod_ind = 0
        confidence = 0.88

    rid = rule_id or f"CUST-PTP-{setting}-{col1}-{col2}"
    draft = {
        "rule_id": rid,
        "edit_type": "CUSTOM_PTP",
        "name": f"Custom PTP: {col1} + {col2} ({'ModInd=1 bypass' if mod_ind == 1 else 'ModInd=0 hard'})",
        "description": raw,
        "setting": setting,
        "effective_date": format_yyyymmdd(eff_date),
        "deletion_date": format_yyyymmdd(del_date),
        "action": action,
        "col1_code": col1,
        "col2_code": col2,
        "modifier_indicator": mod_ind,
        "allowed_bypass_modifiers": bypass_mods,
        "hcpcs_code": None,
        "mue_value": None,
        "adjudication_indicator": 1,
        "raw_text": raw,
        "author": author,
    }
    return {"draft": draft, "confidence": confidence, "warnings": warnings, "parser": "deterministic-ast-v1"}


class SmartRuleEditor:
    """Versioned rule editor with conflict detection, simulation, and hot-reload publish."""

    def __init__(self, registry: TemporalTableRegistry, engine: NCCIRulesEngine) -> None:
        self._registry = registry
        self._engine = engine
        self._rules: dict[str, list[CustomRule]] = {}  # rule_id -> version history list
        self._audit_log: list[RuleVersionEntry] = []

    def _active_rules(self) -> list[CustomRule]:
        active: list[CustomRule] = []
        for versions in self._rules.values():
            latest = versions[-1]
            if latest.active:
                active.append(latest)
        return active

    def list_rules(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rid, versions in sorted(self._rules.items()):
            latest = versions[-1]
            out.append({
                **asdict(latest),
                "effective_date": format_yyyymmdd(latest.effective_date),
                "deletion_date": format_yyyymmdd(latest.deletion_date),
                "total_versions": len(versions),
            })
        return out

    def get_rule_history(self, rule_id: str) -> list[dict[str, Any]]:
        versions = self._rules.get(rule_id)
        if not versions:
            raise KeyError(f"Rule {rule_id!r} not found")
        return [
            {
                **asdict(v),
                "effective_date": format_yyyymmdd(v.effective_date),
                "deletion_date": format_yyyymmdd(v.deletion_date),
            }
            for v in versions
        ]

    def audit_log(self) -> list[dict[str, Any]]:
        return [asdict(e) for e in self._audit_log]

    def build_rule_from_dict(self, payload: dict[str, Any]) -> CustomRule:
        rid = payload["rule_id"].strip().upper()
        next_ver = len(self._rules.get(rid, [])) + 1
        eff = parse_yyyymmdd(payload.get("effective_date"))
        if eff is None:
            raise ValueError("effective_date is required")
        dele = parse_yyyymmdd(payload.get("deletion_date"))
        if dele is not None and dele < eff:
            raise ValueError("deletion_date cannot precede effective_date")
        bypass_mods = tuple(m.strip().upper() for m in (payload.get("allowed_bypass_modifiers") or []) if m.strip())
        return CustomRule(
            rule_id=rid,
            version=next_ver,
            edit_type=payload["edit_type"],
            name=payload.get("name") or rid,
            description=payload.get("description") or payload.get("raw_text") or "",
            setting=payload.get("setting", "PRA"),
            effective_date=eff,
            deletion_date=dele,
            action=payload.get("action", "DENY"),
            col1_code=(payload.get("col1_code") or "").strip().upper() or None,
            col2_code=(payload.get("col2_code") or "").strip().upper() or None,
            modifier_indicator=int(payload.get("modifier_indicator", 0)),
            allowed_bypass_modifiers=bypass_mods,
            hcpcs_code=(payload.get("hcpcs_code") or "").strip().upper() or None,
            mue_value=int(payload["mue_value"]) if payload.get("mue_value") is not None else None,
            adjudication_indicator=int(payload.get("adjudication_indicator", 1)),
            raw_text=payload.get("raw_text", ""),
            author=payload.get("author", "analyst"),
            active=True,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def _dates_overlap(e1: int, d1: int | None, e2: int, d2: int | None) -> bool:
        end1 = d1 if d1 is not None else 99991231
        end2 = d2 if d2 is not None else 99991231
        return e1 <= end2 and e2 <= end1

    def detect_conflicts(self, candidate: CustomRule) -> list[RuleConflict]:
        """Detect duplicates, contradictions, subsumptions, and symmetric pairs vs CMS + custom rules."""
        conflicts: list[RuleConflict] = []
        snap = self._registry.snapshot()
        q_snap = snap.resolve_quarter(candidate.effective_date)

        # 1. Check against active CMS NCCI baseline table for the effective quarter
        if q_snap is not None:
            if candidate.edit_type == "CUSTOM_PTP" and candidate.col1_code and candidate.col2_code:
                ptp_map = q_snap.ptp_oph if candidate.setting == "OPH" else q_snap.ptp_pra
                pair = (candidate.col1_code, candidate.col2_code)
                rev_pair = (candidate.col2_code, candidate.col1_code)
                cms_rule = ptp_map.get(pair)
                if cms_rule is not None and self._dates_overlap(
                    candidate.effective_date,
                    candidate.deletion_date,
                    cms_rule.effective_date,
                    None if cms_rule.deletion_date == 99991231 else cms_rule.deletion_date,
                ):
                    if cms_rule.modifier_indicator == candidate.modifier_indicator:
                        conflicts.append(
                            RuleConflict(
                                severity="WARNING",
                                conflict_type="DUPLICATE",
                                existing_rule_id=cms_rule.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"Exact PTP pair {pair[0]}/{pair[1]} with Modifier Indicator "
                                    f"{cms_rule.modifier_indicator} already exists in CMS {q_snap.version}."
                                ),
                                recommendation="Avoid duplicating active CMS NCCI rules unless narrowing allowed bypass modifiers.",
                            )
                        )
                    elif candidate.modifier_indicator == 1 and cms_rule.modifier_indicator == 0:
                        conflicts.append(
                            RuleConflict(
                                severity="ERROR",
                                conflict_type="CONTRADICTION",
                                existing_rule_id=cms_rule.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"Candidate allows modifier bypass (ModInd=1) for {pair[0]}/{pair[1]}, "
                                    f"but CMS {q_snap.version} enforces ModInd=0 (bypass NOT allowed)."
                                ),
                                recommendation="Keep ModInd=0 to remain compliant with CMS NCCI policy.",
                            )
                        )
                    elif candidate.modifier_indicator == 0 and cms_rule.modifier_indicator == 1:
                        conflicts.append(
                            RuleConflict(
                                severity="INFO",
                                conflict_type="SUBSUMPTION",
                                existing_rule_id=cms_rule.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"Candidate tightens CMS {q_snap.version} rule {cms_rule.rule_id} "
                                    f"from ModInd=1 to ModInd=0 (stricter health-plan edit)."
                                ),
                                recommendation="Run Impact Simulation to verify expected denial lift before publishing.",
                            )
                        )
                rev_rule = ptp_map.get(rev_pair)
                if rev_rule is not None and cms_rule is None:
                    conflicts.append(
                        RuleConflict(
                            severity="WARNING",
                            conflict_type="SYMMETRIC_PAIR",
                            existing_rule_id=rev_rule.rule_id,
                            existing_source=f"CMS {q_snap.version}",
                            message=(
                                f"Reversed pair {rev_pair[0]}/{rev_pair[1]} exists in CMS {q_snap.version} "
                                f"({rev_rule.rule_id}); candidate swaps Column 1 and Column 2."
                            ),
                            recommendation="Verify Column 1 (comprehensive) vs Column 2 (component) ordering.",
                        )
                    )

            elif candidate.edit_type == "CUSTOM_MUE" and candidate.hcpcs_code and candidate.mue_value is not None:
                mue_map = (
                    q_snap.mue_oph if candidate.setting == "OPH"
                    else q_snap.mue_dme if candidate.setting == "DME"
                    else q_snap.mue_pra
                )
                cms_m = mue_map.get(candidate.hcpcs_code)
                if cms_m is not None:
                    if cms_m.mue_value == candidate.mue_value and cms_m.adjudication_indicator == candidate.adjudication_indicator:
                        conflicts.append(
                            RuleConflict(
                                severity="WARNING",
                                conflict_type="DUPLICATE",
                                existing_rule_id=cms_m.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"MUE for {candidate.hcpcs_code} (max {cms_m.mue_value}, MAI={cms_m.adjudication_indicator}) "
                                    f"already exists in CMS {q_snap.version}."
                                ),
                                recommendation="No custom overlay needed unless setting a stricter threshold.",
                            )
                        )
                    elif candidate.mue_value > cms_m.mue_value:
                        conflicts.append(
                            RuleConflict(
                                severity="ERROR",
                                conflict_type="THRESHOLD_MISMATCH",
                                existing_rule_id=cms_m.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"Candidate allows {candidate.mue_value} units for {candidate.hcpcs_code}, "
                                    f"which is LOOSER than CMS {q_snap.version} limit ({cms_m.mue_value})."
                                ),
                                recommendation="Lower candidate MUE value or confirm intentional plan-level override.",
                            )
                        )
                    elif candidate.mue_value < cms_m.mue_value:
                        conflicts.append(
                            RuleConflict(
                                severity="INFO",
                                conflict_type="SUBSUMPTION",
                                existing_rule_id=cms_m.rule_id,
                                existing_source=f"CMS {q_snap.version}",
                                message=(
                                    f"Candidate tightens {candidate.hcpcs_code} MUE from CMS {cms_m.mue_value} "
                                    f"down to {candidate.mue_value} units."
                                ),
                                recommendation="Run Impact Simulation to inspect affected claims.",
                            )
                        )

        # 2. Check against other active custom rules
        for existing in self._active_rules():
            if existing.rule_id == candidate.rule_id or existing.setting != candidate.setting:
                continue
            if not self._dates_overlap(candidate.effective_date, candidate.deletion_date, existing.effective_date, existing.deletion_date):
                continue
            if candidate.edit_type == "CUSTOM_PTP" and existing.edit_type == "CUSTOM_PTP":
                if (candidate.col1_code, candidate.col2_code) == (existing.col1_code, existing.col2_code):
                    conflicts.append(
                        RuleConflict(
                            severity="ERROR" if candidate.modifier_indicator != existing.modifier_indicator else "WARNING",
                            conflict_type="CONTRADICTION" if candidate.modifier_indicator != existing.modifier_indicator else "DUPLICATE",
                            existing_rule_id=existing.rule_id,
                            existing_source=f"CUSTOM v{existing.version}",
                            message=f"Overlaps active custom rule {existing.rule_id} for {existing.col1_code}/{existing.col2_code}.",
                            recommendation="Update or disable the existing custom rule instead of adding a conflicting overlay.",
                        )
                    )
                elif (candidate.col1_code, candidate.col2_code) == (existing.col2_code, existing.col1_code):
                    conflicts.append(
                        RuleConflict(
                            severity="WARNING",
                            conflict_type="SYMMETRIC_PAIR",
                            existing_rule_id=existing.rule_id,
                            existing_source=f"CUSTOM v{existing.version}",
                            message=f"Symmetric reversal of custom rule {existing.rule_id} ({existing.col1_code}/{existing.col2_code}).",
                            recommendation="Confirm column ordering to avoid double denials.",
                        )
                    )
            elif candidate.edit_type == "CUSTOM_MUE" and existing.edit_type == "CUSTOM_MUE":
                if candidate.hcpcs_code == existing.hcpcs_code:
                    conflicts.append(
                        RuleConflict(
                            severity="WARNING",
                            conflict_type="THRESHOLD_MISMATCH" if candidate.mue_value != existing.mue_value else "DUPLICATE",
                            existing_rule_id=existing.rule_id,
                            existing_source=f"CUSTOM v{existing.version}",
                            message=f"Overlaps custom MUE rule {existing.rule_id} (max {existing.mue_value}) for {existing.hcpcs_code}.",
                            recommendation="Consolidate into a single versioned rule.",
                        )
                    )
        return conflicts

    def simulate_impact(
        self,
        candidate: CustomRule,
        sample_claims: Sequence[ClaimLine],
        max_samples: int = 10,
    ) -> dict[str, Any]:
        """Dry-run candidate rule against a claim cohort without modifying live tables."""
        t0 = time.perf_counter()
        baseline_res = self._engine.adjudicate(sample_claims)

        # Build isolated temporary registry snapshot with candidate added
        temp_reg = TemporalTableRegistry()
        live_snap = self._registry.snapshot()
        # Copy live quarters directly (immutable, zero copy overhead!)
        temp_reg._active_snapshot = live_snap  # noqa: SLF001
        temp_rules = [r for r in self._active_rules() if r.rule_id != candidate.rule_id] + [candidate]
        temp_reg.hot_reload_custom_rules(temp_rules, reason="dry-run simulation")
        sim_engine = NCCIRulesEngine(temp_reg)
        sim_res = sim_engine.adjudicate(sample_claims)

        base_keys = {(e.claim_id, e.line_num, e.rule_id) for e in baseline_res.edits_fired}
        new_edits = [e for e in sim_res.edits_fired if (e.claim_id, e.line_num, e.rule_id) not in base_keys]
        removed_count = len(base_keys - {(e.claim_id, e.line_num, e.rule_id) for e in sim_res.edits_fired})
        affected_claims = sorted({e.claim_id for e in new_edits})
        delta_savings = round(sim_res.total_estimated_savings - baseline_res.total_estimated_savings, 2)
        conflicts = self.detect_conflicts(candidate)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        error_count = sum(1 for c in conflicts if c.severity == "ERROR")
        if error_count > 0:
            recommendation = "BLOCK — Resolve ERROR-level conflicts before publishing."
        elif len(new_edits) == 0:
            recommendation = "REVIEW — Zero incremental hits on sample cohort (verify codes/dates)."
        else:
            recommendation = f"SAFE TO PUBLISH — Catches {len(new_edits)} incremental edit(s) across {len(affected_claims)} claim(s)."

        return {
            "rule_id": candidate.rule_id,
            "sample_lines": len(sample_claims),
            "baseline_edits": len(baseline_res.edits_fired),
            "simulated_edits": len(sim_res.edits_fired),
            "new_edits_count": len(new_edits),
            "removed_edits_count": removed_count,
            "affected_claims_count": len(affected_claims),
            "delta_estimated_savings": delta_savings,
            "simulation_ms": round(elapsed_ms, 2),
            "conflicts": [asdict(c) for c in conflicts],
            "sample_new_edits": [
                {
                    "claim_id": e.claim_id,
                    "line_num": e.line_num,
                    "date_of_service": e.date_of_service,
                    "hcpcs_code": e.hcpcs_code,
                    "paired_code": e.paired_code,
                    "estimated_impact": round(e.estimated_impact, 2),
                    "explanation": e.explanation,
                }
                for e in new_edits[:max_samples]
            ],
            "recommendation": recommendation,
        }

    def publish_rule(self, candidate: CustomRule, force: bool = False) -> dict[str, Any]:
        """Publish a new or updated rule version with atomic zero-downtime hot reload."""
        conflicts = self.detect_conflicts(candidate)
        errors = [c for c in conflicts if c.severity == "ERROR"]
        if errors and not force:
            raise ValueError(
                f"Cannot publish {candidate.rule_id}: {len(errors)} ERROR conflict(s) detected. "
                f"First: {errors[0].message}"
            )

        versions = self._rules.setdefault(candidate.rule_id, [])
        action = "CREATE" if not versions else "UPDATE"
        diff: dict[str, Any] = {}
        if versions:
            prev = asdict(versions[-1])
            curr = asdict(candidate)
            for k in curr:
                if k not in ("version", "created_at") and prev.get(k) != curr.get(k):
                    diff[k] = {"from": prev.get(k), "to": curr.get(k)}
        versions.append(candidate)

        self._audit_log.append(
            RuleVersionEntry(
                rule_id=candidate.rule_id,
                version=candidate.version,
                action=action,
                author=candidate.author,
                timestamp=candidate.created_at,
                diff=diff,
                rule_snapshot=asdict(candidate),
            )
        )
        reload_event = self._registry.hot_reload_custom_rules(
            self._active_rules(),
            reason=f"{action} {candidate.rule_id} v{candidate.version}",
        )
        return {
            "status": "PUBLISHED",
            "rule_id": candidate.rule_id,
            "version": candidate.version,
            "conflicts_count": len(conflicts),
            "conflicts": [asdict(c) for c in conflicts],
            "reload_event": reload_event,
        }

    def rollback_rule(self, rule_id: str, target_version: int, author: str = "analyst") -> dict[str, Any]:
        """Roll back a custom rule to an earlier version while recording full lineage."""
        versions = self._rules.get(rule_id)
        if not versions:
            raise KeyError(f"Rule {rule_id!r} not found")
        target = next((v for v in versions if v.version == target_version), None)
        if target is None:
            raise ValueError(f"Version {target_version} not found for rule {rule_id!r}")
        new_ver = versions[-1].version + 1
        restored = CustomRule(
            **{
                **asdict(target),
                "version": new_ver,
                "author": author,
                "active": True,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        versions.append(restored)
        self._audit_log.append(
            RuleVersionEntry(
                rule_id=rule_id,
                version=new_ver,
                action="ROLLBACK",
                author=author,
                timestamp=restored.created_at,
                diff={"restored_from_version": target_version},
                rule_snapshot=asdict(restored),
            )
        )
        reload_event = self._registry.hot_reload_custom_rules(
            self._active_rules(),
            reason=f"ROLLBACK {rule_id} to v{target_version} (as v{new_ver})",
        )
        return {"status": "ROLLED_BACK", "rule_id": rule_id, "new_version": new_ver, "reload_event": reload_event}

    def disable_rule(self, rule_id: str, author: str = "analyst") -> dict[str, Any]:
        versions = self._rules.get(rule_id)
        if not versions:
            raise KeyError(f"Rule {rule_id!r} not found")
        prev = versions[-1]
        new_ver = prev.version + 1
        disabled = CustomRule(
            **{
                **asdict(prev),
                "version": new_ver,
                "active": False,
                "author": author,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        versions.append(disabled)
        self._audit_log.append(
            RuleVersionEntry(
                rule_id=rule_id,
                version=new_ver,
                action="DISABLE",
                author=author,
                timestamp=disabled.created_at,
                diff={"active": {"from": prev.active, "to": False}},
                rule_snapshot=asdict(disabled),
            )
        )
        reload_event = self._registry.hot_reload_custom_rules(
            self._active_rules(),
            reason=f"DISABLE {rule_id} (v{new_ver})",
        )
        return {"status": "DISABLED", "rule_id": rule_id, "version": new_ver, "reload_event": reload_event}
