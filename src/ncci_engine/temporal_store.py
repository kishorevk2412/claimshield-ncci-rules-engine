"""Quarter-aware immutable table store with lock-free atomic RCU hot reload.

Concurrency guarantee:
    Every reader thread acquires `self._active_snapshot` exactly once (an atomic
    Python reference read) and evaluates the entire claim or batch against that
    frozen `QuarterTableSnapshot` map. Background reloads construct a completely
    new immutable `RegistrySnapshot` and swap a single pointer under a writer
    lock that NEVER blocks readers. Result: zero downtime, zero dropped claims,
    and guaranteed temporal isolation (a Q1 claim uses Q1 rules even after Q3
    and Q4 tables are hot-reloaded).
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .models import (
    CustomRule,
    MUERule,
    PTPRule,
    SettingType,
    encode_modifiers,
    quarter_label_to_idx,
    yyyymmdd_to_quarter_idx,
)


@dataclass(frozen=True, slots=True)
class CompactPTPRule:
    """Hot-path tuple-like representation of a PTP rule."""

    rule_id: str
    effective_date: int
    deletion_date: int  # 99991231 if active (avoids None branch on hot path)
    modifier_indicator: int  # 0, 1, or 9
    rationale: str
    table_version: str
    source: str
    allowed_bypass_mask: int  # 0 means use ALL_BYPASS_MASK for standard CMS edits
    action: str  # DENY / REVIEW / FLAG


@dataclass(frozen=True, slots=True)
class CompactMUERule:
    """Hot-path representation of an MUE rule."""

    rule_id: str
    mue_value: int
    adjudication_indicator: int  # 1=Line, 2=DOS Policy, 3=DOS Clinical
    effective_date: int
    deletion_date: int  # 99991231 if active
    rationale: str
    table_version: str
    source: str
    action: str  # DENY / REVIEW / FLAG


@dataclass(frozen=True)
class QuarterTableSnapshot:
    """Immutable compiled NCCI rule tables for a single CMS quarter (e.g., 2025Q1)."""

    quarter: str
    quarter_idx: int
    version: str
    loaded_at: str
    checksum: str
    # Fast lookup maps: (col1, col2) -> CompactPTPRule
    ptp_pra: dict[tuple[str, str], CompactPTPRule]
    ptp_oph: dict[tuple[str, str], CompactPTPRule]
    # Fast skip sets: col1 codes that appear in at least one active PTP pair
    ptp_pra_col1: frozenset[str]
    ptp_oph_col1: frozenset[str]
    # Secondary lookup: col2 codes appearing in PTP pairs (fast bidirectional claim scan)
    ptp_pra_col2: frozenset[str]
    ptp_oph_col2: frozenset[str]
    # MUE maps: hcpcs_code -> CompactMUERule
    mue_pra: dict[str, CompactMUERule]
    mue_oph: dict[str, CompactMUERule]
    mue_dme: dict[str, CompactMUERule]
    # Raw rule counts for reporting
    ptp_rule_count: int
    mue_rule_count: int
    # Tuple index of (col1 -> list[col2]) for fast sparse pair checks
    ptp_pra_adj: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ptp_oph_adj: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def metadata(self) -> dict[str, Any]:
        return {
            "quarter": self.quarter,
            "version": self.version,
            "loaded_at": self.loaded_at,
            "checksum": self.checksum[:12],
            "ptp_pra_count": len(self.ptp_pra),
            "ptp_oph_count": len(self.ptp_oph),
            "mue_pra_count": len(self.mue_pra),
            "mue_oph_count": len(self.mue_oph),
            "mue_dme_count": len(self.mue_dme),
            "total_rules": self.ptp_rule_count + self.mue_rule_count,
        }


@dataclass(frozen=True)
class RegistrySnapshot:
    """Immutable point-in-time snapshot of ALL loaded quarters + active custom rules."""

    generation: int
    created_at: str
    quarters: dict[int, QuarterTableSnapshot]
    sorted_quarter_indices: tuple[int, ...]
    custom_ptp_pra: dict[tuple[str, str], tuple[CompactPTPRule, ...]]
    custom_ptp_oph: dict[tuple[str, str], tuple[CompactPTPRule, ...]]
    custom_ptp_pra_col1: frozenset[str]
    custom_ptp_oph_col1: frozenset[str]
    custom_mue_pra: dict[str, tuple[CompactMUERule, ...]]
    custom_mue_oph: dict[str, tuple[CompactMUERule, ...]]
    custom_mue_dme: dict[str, tuple[CompactMUERule, ...]]
    raw_custom_rules: tuple[CustomRule, ...]
    # Keep last selected quarter count metadata
    quarter_labels: tuple[str, ...]

    def resolve_quarter(self, date_int: int) -> QuarterTableSnapshot | None:
        """Select the exact CMS quarter table for a claim's Date of Service.

        Rules:
            1. Exact quarter match (e.g. DOS in 2025-02-15 -> 2025Q1).
            2. If exact quarter is not loaded, fall back to the latest loaded
               quarter strictly <= DOS quarter (never a future quarter!).
            3. If DOS precedes all loaded quarters, return None (no future leakage).
        """
        q_idx = yyyymmdd_to_quarter_idx(date_int)
        exact = self.quarters.get(q_idx)
        if exact is not None:
            return exact
        # Linear scan over tiny sorted tuple (typically 1-20 quarters)
        candidate: QuarterTableSnapshot | None = None
        for loaded_idx in self.sorted_quarter_indices:
            if loaded_idx <= q_idx:
                candidate = self.quarters[loaded_idx]
            else:
                break
        return candidate


def _compute_checksum(ptp_rules: list[PTPRule], mue_rules: list[MUERule], quarter: str) -> str:
    h = hashlib.sha256()
    h.update(quarter.encode("utf-8"))
    for r in sorted(ptp_rules, key=lambda x: (x.setting, x.col1_code, x.col2_code, x.effective_date)):
        h.update(
            f"|P|{r.setting}|{r.col1_code}|{r.col2_code}|{r.effective_date}|{r.deletion_date}|{r.modifier_indicator}".encode(
                "utf-8"
            )
        )
    for m in sorted(mue_rules, key=lambda x: (x.setting, x.hcpcs_code, x.effective_date)):
        h.update(
            f"|M|{m.setting}|{m.hcpcs_code}|{m.mue_value}|{m.adjudication_indicator}|{m.effective_date}".encode(
                "utf-8"
            )
        )
    return h.hexdigest()


def compile_quarter_snapshot(
    quarter: str,
    ptp_rules: list[PTPRule],
    mue_rules: list[MUERule],
    version: str | None = None,
) -> QuarterTableSnapshot:
    """Compile raw CMS PTP/MUE rules into a frozen, O(1)-indexed QuarterTableSnapshot."""
    q_label = quarter.strip().upper()
    q_idx = quarter_label_to_idx(q_label)
    ver = version or f"{q_label}-v1"
    loaded_at = datetime.now(timezone.utc).isoformat()
    checksum = _compute_checksum(ptp_rules, mue_rules, q_label)

    ptp_pra: dict[tuple[str, str], CompactPTPRule] = {}
    ptp_oph: dict[tuple[str, str], CompactPTPRule] = {}
    pra_adj_mut: dict[str, set[str]] = {}
    oph_adj_mut: dict[str, set[str]] = {}
    pra_c1: set[str] = set()
    pra_c2: set[str] = set()
    oph_c1: set[str] = set()
    oph_c2: set[str] = set()

    for r in ptp_rules:
        del_int = r.deletion_date if r.deletion_date is not None else 99991231
        compact = CompactPTPRule(
            rule_id=r.rule_id,
            effective_date=r.effective_date,
            deletion_date=del_int,
            modifier_indicator=r.modifier_indicator,
            rationale=r.rationale,
            table_version=ver,
            source=r.source,
            allowed_bypass_mask=0,  # Standard CMS NCCI bypass set
            action="DENY",
        )
        key = (r.col1_code, r.col2_code)
        if r.setting == "OPH":
            ptp_oph[key] = compact
            oph_c1.add(r.col1_code)
            oph_c2.add(r.col2_code)
            oph_adj_mut.setdefault(r.col1_code, set()).add(r.col2_code)
        else:
            ptp_pra[key] = compact
            pra_c1.add(r.col1_code)
            pra_c2.add(r.col2_code)
            pra_adj_mut.setdefault(r.col1_code, set()).add(r.col2_code)

    mue_pra: dict[str, CompactMUERule] = {}
    mue_oph: dict[str, CompactMUERule] = {}
    mue_dme: dict[str, CompactMUERule] = {}

    for m in mue_rules:
        del_int = m.deletion_date if m.deletion_date is not None else 99991231
        compact_m = CompactMUERule(
            rule_id=m.rule_id,
            mue_value=m.mue_value,
            adjudication_indicator=m.adjudication_indicator,
            effective_date=m.effective_date,
            deletion_date=del_int,
            rationale=m.rationale,
            table_version=ver,
            source=m.source,
            action="DENY",
        )
        if m.setting == "OPH":
            mue_oph[m.hcpcs_code] = compact_m
        elif m.setting == "DME":
            mue_dme[m.hcpcs_code] = compact_m
        else:
            mue_pra[m.hcpcs_code] = compact_m

    return QuarterTableSnapshot(
        quarter=q_label,
        quarter_idx=q_idx,
        version=ver,
        loaded_at=loaded_at,
        checksum=checksum,
        ptp_pra=ptp_pra,
        ptp_oph=ptp_oph,
        ptp_pra_col1=frozenset(pra_c1),
        ptp_oph_col1=frozenset(oph_c1),
        ptp_pra_col2=frozenset(pra_c2),
        ptp_oph_col2=frozenset(oph_c2),
        mue_pra=mue_pra,
        mue_oph=mue_oph,
        mue_dme=mue_dme,
        ptp_rule_count=len(ptp_pra) + len(ptp_oph),
        mue_rule_count=len(mue_pra) + len(mue_oph) + len(mue_dme),
        ptp_pra_adj={k: tuple(v) for k, v in pra_adj_mut.items()},
        ptp_oph_adj={k: tuple(v) for k, v in oph_adj_mut.items()},
    )


def _compile_custom_rules(
    custom_rules: list[CustomRule],
) -> tuple[
    dict[tuple[str, str], tuple[CompactPTPRule, ...]],
    dict[tuple[str, str], tuple[CompactPTPRule, ...]],
    frozenset[str],
    frozenset[str],
    dict[str, tuple[CompactMUERule, ...]],
    dict[str, tuple[CompactMUERule, ...]],
    dict[str, tuple[CompactMUERule, ...]],
]:
    ptp_pra: dict[tuple[str, str], list[CompactPTPRule]] = {}
    ptp_oph: dict[tuple[str, str], list[CompactPTPRule]] = {}
    pra_c1: set[str] = set()
    oph_c1: set[str] = set()
    mue_pra: dict[str, list[CompactMUERule]] = {}
    mue_oph: dict[str, list[CompactMUERule]] = {}
    mue_dme: dict[str, list[CompactMUERule]] = {}

    for r in custom_rules:
        if not r.active:
            continue
        del_int = r.deletion_date if r.deletion_date is not None else 99991231
        ver = f"CUSTOM-v{r.version}"
        if r.edit_type == "CUSTOM_PTP" and r.col1_code and r.col2_code:
            mask = encode_modifiers(r.allowed_bypass_modifiers) if r.allowed_bypass_modifiers else 0
            compact = CompactPTPRule(
                rule_id=r.rule_id,
                effective_date=r.effective_date,
                deletion_date=del_int,
                modifier_indicator=r.modifier_indicator,
                rationale=r.description or r.name,
                table_version=ver,
                source="CUSTOM",
                allowed_bypass_mask=mask,
                action=r.action,
            )
            key = (r.col1_code, r.col2_code)
            if r.setting == "OPH":
                ptp_oph.setdefault(key, []).append(compact)
                oph_c1.add(r.col1_code)
            else:
                ptp_pra.setdefault(key, []).append(compact)
                pra_c1.add(r.col1_code)
        elif r.edit_type == "CUSTOM_MUE" and r.hcpcs_code and r.mue_value is not None:
            compact_m = CompactMUERule(
                rule_id=r.rule_id,
                mue_value=r.mue_value,
                adjudication_indicator=r.adjudication_indicator,
                effective_date=r.effective_date,
                deletion_date=del_int,
                rationale=r.description or r.name,
                table_version=ver,
                source="CUSTOM",
                action=r.action,
            )
            if r.setting == "OPH":
                mue_oph.setdefault(r.hcpcs_code, []).append(compact_m)
            elif r.setting == "DME":
                mue_dme.setdefault(r.hcpcs_code, []).append(compact_m)
            else:
                mue_pra.setdefault(r.hcpcs_code, []).append(compact_m)

    return (
        {k: tuple(v) for k, v in ptp_pra.items()},
        {k: tuple(v) for k, v in ptp_oph.items()},
        frozenset(pra_c1),
        frozenset(oph_c1),
        {k: tuple(v) for k, v in mue_pra.items()},
        {k: tuple(v) for k, v in mue_oph.items()},
        {k: tuple(v) for k, v in mue_dme.items()},
    )


class TemporalTableRegistry:
    """Thread-safe quarter-aware registry supporting lock-free atomic hot reload."""

    def __init__(self) -> None:
        self._writer_lock = threading.Lock()
        self._history: list[RegistrySnapshot] = []
        self._reload_events: list[dict[str, Any]] = []
        empty = RegistrySnapshot(
            generation=0,
            created_at=datetime.now(timezone.utc).isoformat(),
            quarters={},
            sorted_quarter_indices=(),
            custom_ptp_pra={},
            custom_ptp_oph={},
            custom_ptp_pra_col1=frozenset(),
            custom_ptp_oph_col1=frozenset(),
            custom_mue_pra={},
            custom_mue_oph={},
            custom_mue_dme={},
            raw_custom_rules=(),
            quarter_labels=(),
        )
        # Single atomic reference read by all adjudication threads without locking
        self._active_snapshot: RegistrySnapshot = empty
        self._history.append(empty)

    def snapshot(self) -> RegistrySnapshot:
        """Lock-free O(1) read of the current immutable registry snapshot."""
        return self._active_snapshot

    def hot_reload_quarter(
        self,
        quarter: str,
        ptp_rules: list[PTPRule],
        mue_rules: list[MUERule],
        version: str | None = None,
        reason: str = "Quarterly CMS NCCI update",
    ) -> dict[str, Any]:
        """Atomically compile and swap a new/updated quarter while claims run live.

        Previously loaded quarters remain intact inside the new snapshot so
        historical claims keep resolving to their exact date-of-service quarter.
        """
        t0 = time.perf_counter()
        q_label = quarter.strip().upper()

        # Build the heavy compiled quarter OUTSIDE the writer lock for minimal stall
        new_q_snap = compile_quarter_snapshot(q_label, ptp_rules, mue_rules, version=version)

        with self._writer_lock:
            current = self._active_snapshot
            prev_q = current.quarters.get(new_q_snap.quarter_idx)

            # Copy-on-write shallow copy of the quarter map
            new_quarters = dict(current.quarters)
            new_quarters[new_q_snap.quarter_idx] = new_q_snap
            sorted_indices = tuple(sorted(new_quarters.keys()))
            quarter_labels = tuple(new_quarters[i].quarter for i in sorted_indices)

            new_snap = RegistrySnapshot(
                generation=current.generation + 1,
                created_at=datetime.now(timezone.utc).isoformat(),
                quarters=new_quarters,
                sorted_quarter_indices=sorted_indices,
                custom_ptp_pra=current.custom_ptp_pra,
                custom_ptp_oph=current.custom_ptp_oph,
                custom_ptp_pra_col1=current.custom_ptp_pra_col1,
                custom_ptp_oph_col1=current.custom_ptp_oph_col1,
                custom_mue_pra=current.custom_mue_pra,
                custom_mue_oph=current.custom_mue_oph,
                custom_mue_dme=current.custom_mue_dme,
                raw_custom_rules=current.raw_custom_rules,
                quarter_labels=quarter_labels,
            )

            # Compute diff summary against previous version of this quarter
            diff_summary = self._diff_quarters(prev_q, new_q_snap)

            # Atomic pointer swap (readers never see a torn state!)
            self._active_snapshot = new_snap
            self._history.append(new_snap)

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            event = {
                "event": "HOT_RELOAD_QUARTER",
                "generation": new_snap.generation,
                "quarter": q_label,
                "version": new_q_snap.version,
                "reason": reason,
                "timestamp": new_snap.created_at,
                "compile_and_swap_ms": round(elapsed_ms, 3),
                "reader_downtime_ms": 0.0,
                "diff": diff_summary,
                "checksum": new_q_snap.checksum[:12],
            }
            self._reload_events.append(event)
            return event

    def hot_reload_custom_rules(
        self,
        custom_rules: list[CustomRule],
        reason: str = "Smart Rule Editor publish",
    ) -> dict[str, Any]:
        """Atomically swap the compiled custom rule overlays with zero downtime."""
        t0 = time.perf_counter()
        compiled = _compile_custom_rules(custom_rules)
        with self._writer_lock:
            current = self._active_snapshot
            new_snap = RegistrySnapshot(
                generation=current.generation + 1,
                created_at=datetime.now(timezone.utc).isoformat(),
                quarters=current.quarters,
                sorted_quarter_indices=current.sorted_quarter_indices,
                custom_ptp_pra=compiled[0],
                custom_ptp_oph=compiled[1],
                custom_ptp_pra_col1=compiled[2],
                custom_ptp_oph_col1=compiled[3],
                custom_mue_pra=compiled[4],
                custom_mue_oph=compiled[5],
                custom_mue_dme=compiled[6],
                raw_custom_rules=tuple(custom_rules),
                quarter_labels=current.quarter_labels,
            )
            self._active_snapshot = new_snap
            self._history.append(new_snap)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            event = {
                "event": "HOT_RELOAD_CUSTOM",
                "generation": new_snap.generation,
                "active_custom_rules": sum(1 for r in custom_rules if r.active),
                "reason": reason,
                "timestamp": new_snap.created_at,
                "compile_and_swap_ms": round(elapsed_ms, 3),
                "reader_downtime_ms": 0.0,
            }
            self._reload_events.append(event)
            return event

    def rollback_to_generation(self, target_generation: int) -> dict[str, Any]:
        """Instant O(1) rollback to any previous immutable snapshot generation."""
        with self._writer_lock:
            target = next((s for s in self._history if s.generation == target_generation), None)
            if target is None:
                raise ValueError(f"Snapshot generation {target_generation} not found")
            current = self._active_snapshot
            restored = RegistrySnapshot(
                generation=current.generation + 1,
                created_at=datetime.now(timezone.utc).isoformat(),
                quarters=target.quarters,
                sorted_quarter_indices=target.sorted_quarter_indices,
                custom_ptp_pra=target.custom_ptp_pra,
                custom_ptp_oph=target.custom_ptp_oph,
                custom_ptp_pra_col1=target.custom_ptp_pra_col1,
                custom_ptp_oph_col1=target.custom_ptp_oph_col1,
                custom_mue_pra=target.custom_mue_pra,
                custom_mue_oph=target.custom_mue_oph,
                custom_mue_dme=target.custom_mue_dme,
                raw_custom_rules=target.raw_custom_rules,
                quarter_labels=target.quarter_labels,
            )
            self._active_snapshot = restored
            self._history.append(restored)
            event = {
                "event": "ROLLBACK",
                "generation": restored.generation,
                "restored_from_generation": target_generation,
                "timestamp": restored.created_at,
                "reader_downtime_ms": 0.0,
            }
            self._reload_events.append(event)
            return event

    def list_quarters(self) -> list[dict[str, Any]]:
        snap = self._active_snapshot
        return [snap.quarters[i].metadata() for i in snap.sorted_quarter_indices]

    def reload_history(self) -> list[dict[str, Any]]:
        return list(self._reload_events)

    @staticmethod
    def _diff_quarters(
        prev: QuarterTableSnapshot | None, curr: QuarterTableSnapshot
    ) -> dict[str, int]:
        if prev is None:
            return {
                "ptp_added": curr.ptp_rule_count,
                "ptp_removed": 0,
                "ptp_modified": 0,
                "mue_added": curr.mue_rule_count,
                "mue_removed": 0,
                "mue_modified": 0,
            }
        prev_ptp_keys = set(prev.ptp_pra) | set(prev.ptp_oph)
        curr_ptp_keys = set(curr.ptp_pra) | set(curr.ptp_oph)
        ptp_mod = 0
        for k in prev.ptp_pra.keys() & curr.ptp_pra.keys():
            if prev.ptp_pra[k].modifier_indicator != curr.ptp_pra[k].modifier_indicator or prev.ptp_pra[k].deletion_date != curr.ptp_pra[k].deletion_date:
                ptp_mod += 1
        for k in prev.ptp_oph.keys() & curr.ptp_oph.keys():
            if prev.ptp_oph[k].modifier_indicator != curr.ptp_oph[k].modifier_indicator or prev.ptp_oph[k].deletion_date != curr.ptp_oph[k].deletion_date:
                ptp_mod += 1

        prev_mue_keys = set(prev.mue_pra) | set(prev.mue_oph) | set(prev.mue_dme)
        curr_mue_keys = set(curr.mue_pra) | set(curr.mue_oph) | set(curr.mue_dme)
        mue_mod = 0
        for attr in ("mue_pra", "mue_oph", "mue_dme"):
            pm, cm = getattr(prev, attr), getattr(curr, attr)
            for k in pm.keys() & cm.keys():
                if pm[k].mue_value != cm[k].mue_value or pm[k].adjudication_indicator != cm[k].adjudication_indicator:
                    mue_mod += 1

        return {
            "ptp_added": len(curr_ptp_keys - prev_ptp_keys),
            "ptp_removed": len(prev_ptp_keys - curr_ptp_keys),
            "ptp_modified": ptp_mod,
            "mue_added": len(curr_mue_keys - prev_mue_keys),
            "mue_removed": len(prev_mue_keys - curr_mue_keys),
            "mue_modified": mue_mod,
        }
