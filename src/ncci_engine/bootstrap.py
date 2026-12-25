"""Convenience bootstrapper loading all curated multi-quarter NCCI tables."""

from __future__ import annotations

from pathlib import Path

from .data_loader import load_claims_csv, load_mue_file, load_ptp_file
from .engine import NCCIRulesEngine
from .models import ClaimLine
from .rule_editor import SmartRuleEditor
from .temporal_store import TemporalTableRegistry

DEFAULT_QUARTERS = ("2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1")


def build_default_app_state(data_dir: str | Path | None = None) -> tuple[TemporalTableRegistry, NCCIRulesEngine, SmartRuleEditor, list[ClaimLine]]:
    root = Path(data_dir) if data_dir is not None else Path(__file__).resolve().parents[2] / "data"
    tables_dir = root / "ncci_tables"
    registry = TemporalTableRegistry()

    for q in DEFAULT_QUARTERS:
        ptp_path = tables_dir / f"ptp_{q}.csv"
        mue_path = tables_dir / f"mue_{q}.csv"
        if ptp_path.exists() and mue_path.exists():
            ptp_rules = load_ptp_file(ptp_path, quarter=q, source="CMS_NCCI")
            mue_rules = load_mue_file(mue_path, quarter=q, source="CMS_NCCI")
            registry.hot_reload_quarter(
                q, ptp_rules, mue_rules,
                version=f"{q}-v1",
                reason=f"Initial load of {q} NCCI PTP & MUE tables",
            )

    engine = NCCIRulesEngine(registry)
    editor = SmartRuleEditor(registry, engine)

    sample_path = root / "sample_claims_10k.csv"
    sample_claims = load_claims_csv(sample_path) if sample_path.exists() else []
    return registry, engine, editor, sample_claims
