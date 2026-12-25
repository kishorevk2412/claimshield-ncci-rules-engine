"""FastAPI REST API & interactive Web Studio server for the NCCI Rules Engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .bootstrap import build_default_app_state
from .data_loader import load_mue_file, load_ptp_file
from .evaluator import evaluate_golden_suite
from .models import ClaimLine, SettingType, parse_yyyymmdd
from .rule_editor import parse_natural_language_rule

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
STATIC_DIR = Path(__file__).resolve().parent / "static"

registry, engine, editor, sample_claims = build_default_app_state(DATA_DIR)

app = FastAPI(
    title="ClaimShield — High-Throughput NCCI Rules Engine (by Team NEXALIENS)",
    version="1.0.0",
    description="Time-aware CMS NCCI PTP & MUE adjudication engine with lock-free hot reload and smart rule editor.",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --- Pydantic request schemas ---

class ClaimLineIn(BaseModel):
    claim_id: str = "CLM-DEMO-001"
    line_num: int = 1
    bene_id: str = "BENE-0001"
    provider_id: str = "NPI-100001"
    date_of_service: str = "2025-11-15"
    hcpcs_code: str
    modifiers: list[str] = Field(default_factory=list)
    units: int = 1
    setting: SettingType = "PRA"
    billed_amount: float = 150.0


class AdjudicateRequest(BaseModel):
    lines: list[ClaimLineIn]
    include_bypassed: bool = True


class ParseRuleRequest(BaseModel):
    text: str
    rule_id: str | None = None
    author: str = "analyst"


class DraftRulePayload(BaseModel):
    rule_id: str
    edit_type: Literal["CUSTOM_PTP", "CUSTOM_MUE"]
    name: str = ""
    description: str = ""
    setting: SettingType = "PRA"
    effective_date: str = "2026-01-01"
    deletion_date: str | None = None
    action: Literal["DENY", "REVIEW", "FLAG"] = "DENY"
    col1_code: str | None = None
    col2_code: str | None = None
    modifier_indicator: int = 0
    allowed_bypass_modifiers: list[str] = Field(default_factory=list)
    hcpcs_code: str | None = None
    mue_value: int | None = None
    adjudication_indicator: int = 1
    raw_text: str = ""
    author: str = "analyst"
    force: bool = False


class HotReloadRequest(BaseModel):
    quarter: str = "2026Q1"
    version: str | None = None
    reason: str = "Operator-triggered zero-downtime hot reload"


class RollbackRuleRequest(BaseModel):
    target_version: int
    author: str = "analyst"


class RollbackSnapshotRequest(BaseModel):
    target_generation: int


@app.get("/", response_class=HTMLResponse)
def index() -> Any:
    html_file = STATIC_DIR / "index.html"
    if html_file.exists():
        return FileResponse(str(html_file))
    return HTMLResponse("<h1>NEXALIENS NCCI Rules Engine API is live. Visit <a href='/docs'>/docs</a>.</h1>")


@app.get("/api/health")
def health() -> dict[str, Any]:
    snap = registry.snapshot()
    return {
        "status": "ok",
        "generation": snap.generation,
        "quarters_loaded": list(snap.quarter_labels),
        "sample_claims_loaded": len(sample_claims),
        "active_custom_rules": sum(1 for r in snap.raw_custom_rules if r.active),
    }


@app.post("/api/adjudicate")
def adjudicate_claims(req: AdjudicateRequest) -> dict[str, Any]:
    try:
        lines = [
            ClaimLine(
                claim_id=ln.claim_id,
                line_num=ln.line_num,
                bene_id=ln.bene_id,
                provider_id=ln.provider_id,
                date_of_service=parse_yyyymmdd(ln.date_of_service) or 20250101,
                hcpcs_code=ln.hcpcs_code.strip().upper(),
                modifiers=tuple(m.strip().upper() for m in ln.modifiers if m.strip()),
                units=ln.units,
                setting=ln.setting,
                billed_amount=ln.billed_amount,
            )
            for ln in req.lines
        ]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    res = engine.adjudicate(lines, include_bypassed=req.include_bypassed)
    return res.to_dict()


@app.get("/api/quarters")
def list_quarters() -> dict[str, Any]:
    snap = registry.snapshot()
    return {
        "generation": snap.generation,
        "quarters": registry.list_quarters(),
        "reload_history": registry.reload_history()[-20:],
    }


@app.post("/api/hot-reload")
def trigger_hot_reload(req: HotReloadRequest) -> dict[str, Any]:
    q = req.quarter.strip().upper()
    ptp_path = DATA_DIR / "ncci_tables" / f"ptp_{q}.csv"
    mue_path = DATA_DIR / "ncci_tables" / f"mue_{q}.csv"
    if not ptp_path.exists() or not mue_path.exists():
        raise HTTPException(status_code=404, detail=f"Quarter files not found for {q}")
    ptp_rules = load_ptp_file(ptp_path, quarter=q, source="CMS_NCCI")
    mue_rules = load_mue_file(mue_path, quarter=q, source="CMS_NCCI")
    snap = registry.snapshot()
    ver = req.version or f"{q}-gen{snap.generation + 1}"
    event = registry.hot_reload_quarter(q, ptp_rules, mue_rules, version=ver, reason=req.reason)
    return event


@app.post("/api/snapshot/rollback")
def rollback_snapshot(req: RollbackSnapshotRequest) -> dict[str, Any]:
    try:
        return registry.rollback_to_generation(req.target_generation)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/rules/parse")
def parse_rule(req: ParseRuleRequest) -> dict[str, Any]:
    try:
        return parse_natural_language_rule(req.text, rule_id=req.rule_id, author=req.author)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/rules/simulate")
def simulate_rule(req: DraftRulePayload) -> dict[str, Any]:
    try:
        candidate = editor.build_rule_from_dict(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return editor.simulate_impact(candidate, sample_claims)


@app.post("/api/rules/publish")
def publish_rule(req: DraftRulePayload) -> dict[str, Any]:
    try:
        candidate = editor.build_rule_from_dict(req.model_dump())
        return editor.publish_rule(candidate, force=req.force)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/rules")
def get_rules() -> dict[str, Any]:
    return {"rules": editor.list_rules(), "audit_log": editor.audit_log()[-30:]}


@app.get("/api/rules/{rule_id}/history")
def get_rule_history(rule_id: str) -> dict[str, Any]:
    try:
        return {"rule_id": rule_id, "versions": editor.get_rule_history(rule_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/rules/{rule_id}/rollback")
def rollback_rule(rule_id: str, req: RollbackRuleRequest) -> dict[str, Any]:
    try:
        return editor.rollback_rule(rule_id, req.target_version, author=req.author)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/rules/{rule_id}")
def disable_rule(rule_id: str) -> dict[str, Any]:
    try:
        return editor.disable_rule(rule_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/reports")
def get_reports() -> dict[str, Any]:
    out: dict[str, Any] = {}
    gold_path = DATA_DIR / "golden_test_cases.json"
    acc_path = REPORTS_DIR / "accuracy_report.json"
    bench_path = REPORTS_DIR / "benchmark_report.json"
    stress_path = REPORTS_DIR / "hot_reload_stress_report.json"
    if acc_path.exists():
        out["accuracy"] = json.loads(acc_path.read_text(encoding="utf-8"))
    elif gold_path.exists():
        out["accuracy"] = evaluate_golden_suite(engine, gold_path)
    if bench_path.exists():
        out["benchmark"] = json.loads(bench_path.read_text(encoding="utf-8"))
    if stress_path.exists():
        out["hot_reload_stress"] = json.loads(stress_path.read_text(encoding="utf-8"))
    for key, fname in (
        ("latency", "latency_report.json"),
        ("national_scale", "national_scale_report.json"),
        ("e2e_io", "e2e_io_report.json"),
    ):
        p = REPORTS_DIR / fname
        if p.exists():
            out[key] = json.loads(p.read_text(encoding="utf-8"))
    return out
