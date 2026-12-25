"""Core data models, constants, and bitmask encodings for NCCI PTP/MUE adjudication.

Note on CPT/HCPCS Descriptions:
    Proprietary AMA CPT descriptions are intentionally NOT stored or reproduced.
    Only numeric/alphanumeric code identifiers and public CMS NCCI rationale
    category labels are used.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any, Literal

# Setting types matching CMS NCCI edit tables
SettingType = Literal["PRA", "OPH", "DME"]


class EditType(str, Enum):
    PTP = "PTP"
    MUE = "MUE"
    CUSTOM_PTP = "CUSTOM_PTP"
    CUSTOM_MUE = "CUSTOM_MUE"


class EditAction(str, Enum):
    DENY = "DENY"
    REVIEW = "REVIEW"
    FLAG = "FLAG"


# CMS-recognized NCCI-associated modifiers capable of bypassing Modifier Indicator = 1 PTP edits.
# (Ref: CMS NCCI Policy Manual, Chapter 1 — General Correct Coding Policies)
DISTINCT_SERVICE_MODIFIERS: frozenset[str] = frozenset(
    {
        "24", "25", "27", "57", "58", "59", "78", "79", "91",
        "XE", "XS", "XP", "XU",
    }
)

ANATOMIC_MODIFIERS: frozenset[str] = frozenset(
    {
        "E1", "E2", "E3", "E4",
        "FA", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9",
        "TA", "T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9",
        "LC", "LD", "LM", "RC", "RI", "LT", "RT",
    }
)

BYPASS_MODIFIERS: frozenset[str] = DISTINCT_SERVICE_MODIFIERS | ANATOMIC_MODIFIERS

# Precompute bitmask mapping for O(1) modifier checks on the hot path
_SORTED_MODS: tuple[str, ...] = tuple(sorted(BYPASS_MODIFIERS))
MODIFIER_TO_BIT: dict[str, int] = {mod: 1 << idx for idx, mod in enumerate(_SORTED_MODS)}
ALL_BYPASS_MASK: int = (1 << len(_SORTED_MODS)) - 1


def encode_modifiers(modifiers: tuple[str, ...] | list[str]) -> int:
    """Encode a list/tuple of modifiers into an integer bitmask for O(1) bypass checks."""
    mask = 0
    for m in modifiers:
        if not m:
            continue
        bit = MODIFIER_TO_BIT.get(m.strip().upper())
        if bit is not None:
            mask |= bit
    return mask


# Public CMS NCCI rationale category descriptions (non-proprietary CMS terminology)
PTP_RATIONALE_MAP: dict[str, str] = {
    "0": "Standards of medical/surgical practice",
    "1": "NCCI Policy Manual coding guideline",
    "2": "Mutually exclusive procedures",
    "3": "CPT/HCPCS manual instruction",
    "4": "Misuse of column 2 code with column 1 code",
    "5": "Anesthesia service included in surgical procedure",
    "6": "Evaluation & Management included in global procedure",
    "7": "Sequential/staged procedure bundling edit",
}

MUE_RATIONALE_MAP: dict[str, str] = {
    "1": "Code Descriptor / CPT Instruction",
    "2": "Anatomic Consideration",
    "3": "CMS Policy",
    "4": "Nature of Equipment",
    "5": "Nature of Service / Procedure",
    "6": "Clinical: Data",
    "7": "Clinical: CMS Workgroup",
    "8": "Prescribing Information",
}

MUE_MAI_DESCRIPTION: dict[int, str] = {
    1: "Claim Line Edit (applies per individual claim line)",
    2: "Date of Service Edit: Policy (absolute cap summed across patient+DOS+code)",
    3: "Date of Service Edit: Clinical (summed across patient+DOS+code; exception may be appealed with documentation)",
}


def parse_yyyymmdd(value: str | int | date | None) -> int | None:
    """Parse date strings (YYYYMMDD, YYYY-MM-DD) or date objects into integer YYYYMMDD."""
    if value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, date):
        return value.year * 10000 + value.month * 100 + value.day
    s = str(value).strip()
    if not s or s == "*" or s.upper() in {"NA", "NULL", "NONE"}:
        return None
    s_clean = s.replace("-", "").replace("/", "")
    if len(s_clean) == 8 and s_clean.isdigit():
        return int(s_clean)
    raise ValueError(f"Unsupported date format: {value!r}")


def format_yyyymmdd(value: int | None) -> str | None:
    """Format integer YYYYMMDD as ISO YYYY-MM-DD string."""
    if value is None:
        return None
    y, rem = divmod(value, 10000)
    m, d = divmod(rem, 100)
    return f"{y:04d}-{m:02d}-{d:02d}"


def yyyymmdd_to_quarter(date_int: int) -> str:
    """Map integer YYYYMMDD to CMS quarter label, e.g. 20260115 -> '2026Q1'."""
    year = date_int // 10000
    month = (date_int % 10000) // 100
    quarter = (month - 1) // 3 + 1
    return f"{year}Q{quarter}"


def yyyymmdd_to_quarter_idx(date_int: int) -> int:
    """Map integer YYYYMMDD to compact monotonic quarter integer for O(1) lookup."""
    year = date_int // 10000
    month = (date_int % 10000) // 100
    return year * 4 + (month - 1) // 3


def quarter_label_to_idx(label: str) -> int:
    """Convert '2026Q1' to compact quarter integer."""
    label = label.strip().upper()
    if "Q" not in label:
        raise ValueError(f"Invalid quarter label: {label!r}")
    year_s, q_s = label.split("Q", 1)
    return int(year_s) * 4 + (int(q_s) - 1)


@dataclass(frozen=True, slots=True)
class PTPRule:
    """Immutable CMS NCCI Procedure-to-Procedure (PTP) edit rule."""

    rule_id: str
    col1_code: str
    col2_code: str
    effective_date: int  # YYYYMMDD
    deletion_date: int | None  # YYYYMMDD or None if active
    modifier_indicator: int  # 0=not allowed, 1=allowed w/ bypass mod, 9=not applicable
    setting: SettingType  # "PRA" or "OPH"
    rationale: str = "1"
    quarter: str = ""
    source: str = "CMS_NCCI"


@dataclass(frozen=True, slots=True)
class MUERule:
    """Immutable CMS NCCI Medically Unlikely Edit (MUE) rule."""

    rule_id: str
    hcpcs_code: str
    mue_value: int
    adjudication_indicator: int  # 1=Line, 2=DOS Policy, 3=DOS Clinical
    setting: SettingType  # "PRA", "OPH", or "DME"
    effective_date: int  # YYYYMMDD
    deletion_date: int | None = None
    rationale: str = "5"
    quarter: str = ""
    source: str = "CMS_NCCI"


@dataclass(frozen=True, slots=True)
class CustomRule:
    """User-authored rule created through the Smart Rule Editor."""

    rule_id: str
    version: int
    edit_type: Literal["CUSTOM_PTP", "CUSTOM_MUE"]
    name: str
    description: str
    setting: SettingType
    effective_date: int  # YYYYMMDD
    deletion_date: int | None
    action: Literal["DENY", "REVIEW", "FLAG"] = "DENY"
    # PTP fields
    col1_code: str | None = None
    col2_code: str | None = None
    modifier_indicator: int = 0
    allowed_bypass_modifiers: tuple[str, ...] = ()
    # MUE fields
    hcpcs_code: str | None = None
    mue_value: int | None = None
    adjudication_indicator: int = 1
    # Provenance
    raw_text: str = ""
    author: str = "analyst"
    active: bool = True
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class ClaimLine:
    """Normalized claim line for adjudication (DE-SynPUF compatible schema)."""

    claim_id: str
    line_num: int
    bene_id: str
    provider_id: str
    date_of_service: int  # YYYYMMDD
    hcpcs_code: str
    modifiers: tuple[str, ...] = ()
    units: int = 1
    setting: SettingType = "PRA"
    billed_amount: float = 0.0
    place_of_service: str = "11"


@dataclass(frozen=True, slots=True)
class FiredEdit:
    """Explainable edit output produced when a rule triggers on a claim line."""

    claim_id: str
    line_num: int
    bene_id: str
    date_of_service: str
    hcpcs_code: str
    edit_type: str  # PTP, MUE, CUSTOM_PTP, CUSTOM_MUE
    action: str  # DENY, REVIEW, FLAG
    rule_id: str
    table_type: str  # PTP-PRA, PTP-OPH, MUE-PRA, MUE-OPH, MUE-DME, CUSTOM
    table_version: str  # e.g., 2025Q1-v1
    effective_date: str
    deletion_date: str | None
    indicator: int  # modifier_indicator for PTP; adjudication_indicator for MUE
    paired_code: str | None
    paired_line_num: int | None
    billed_units: int
    allowed_units: int | None
    bypassed: bool
    bypass_modifier_used: str | None
    explanation: str
    estimated_impact: float = 0.0


@dataclass(slots=True)
class AdjudicationResult:
    """Summary result returned for a claim or batch adjudication request."""

    lines_processed: int
    edits_fired: list[FiredEdit]
    elapsed_ms: float
    snapshot_generation: int
    quarters_used: list[str]
    bypassed_count: int = 0
    total_estimated_savings: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines_processed": self.lines_processed,
            "edits_count": len(self.edits_fired),
            "bypassed_count": self.bypassed_count,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "snapshot_generation": self.snapshot_generation,
            "quarters_used": self.quarters_used,
            "total_estimated_savings": round(self.total_estimated_savings, 2),
            "edits_fired": [
                {
                    "claim_id": e.claim_id,
                    "line_num": e.line_num,
                    "bene_id": e.bene_id,
                    "date_of_service": e.date_of_service,
                    "hcpcs_code": e.hcpcs_code,
                    "edit_type": e.edit_type,
                    "action": e.action,
                    "rule_id": e.rule_id,
                    "table_type": e.table_type,
                    "table_version": e.table_version,
                    "effective_date": e.effective_date,
                    "deletion_date": e.deletion_date,
                    "indicator": e.indicator,
                    "paired_code": e.paired_code,
                    "paired_line_num": e.paired_line_num,
                    "billed_units": e.billed_units,
                    "allowed_units": e.allowed_units,
                    "bypassed": e.bypassed,
                    "bypass_modifier_used": e.bypass_modifier_used,
                    "explanation": e.explanation,
                    "estimated_impact": round(e.estimated_impact, 2),
                }
                for e in self.edits_fired
            ],
        }


@dataclass(frozen=True, slots=True)
class RuleConflict:
    """Conflict, duplicate, or overlap warning detected by Smart Rule Editor."""

    severity: Literal["ERROR", "WARNING", "INFO"]
    conflict_type: str  # DUPLICATE, CONTRADICTION, SUBSUMPTION, SYMMETRIC_PAIR, THRESHOLD_MISMATCH
    existing_rule_id: str
    existing_source: str
    message: str
    recommendation: str


@dataclass(frozen=True, slots=True)
class RuleVersionEntry:
    """Immutable audit log record for custom rule lifecycle changes."""

    rule_id: str
    version: int
    action: str  # CREATE, UPDATE, DISABLE, ROLLBACK
    author: str
    timestamp: str
    diff: dict[str, Any] = field(default_factory=dict)
    rule_snapshot: dict[str, Any] = field(default_factory=dict)
