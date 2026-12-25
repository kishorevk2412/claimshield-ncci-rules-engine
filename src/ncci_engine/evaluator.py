"""Evaluation harness measuring Precision, Recall, F1, and Accuracy on golden expected-edit cases."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .engine import NCCIRulesEngine
from .models import ClaimLine, SettingType, parse_yyyymmdd


def evaluate_golden_suite(engine: NCCIRulesEngine, golden_path: str | Path) -> dict[str, Any]:
    """Run all labeled golden test cases and compute exact metrics per category & overall."""
    p = Path(golden_path)
    cases = json.loads(p.read_text(encoding="utf-8"))

    tp = fp = fn = tn = 0
    cat_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "cases": 0})
    mismatches: list[dict[str, Any]] = []
    version_checks_passed = 0
    version_checks_total = 0

    for case in cases:
        cat = case["category"]
        cat_stats[cat]["cases"] += 1
        lines = [
            ClaimLine(
                claim_id=ln["claim_id"],
                line_num=int(ln["line_num"]),
                bene_id=ln["bene_id"],
                provider_id=ln.get("provider_id", "PRV001"),
                date_of_service=parse_yyyymmdd(ln["date_of_service"]) or 20250101,
                hcpcs_code=ln["hcpcs_code"].upper(),
                modifiers=tuple(m.upper() for m in ln.get("modifiers", [])),
                units=int(ln.get("units", 1)),
                setting=ln.get("setting", "PRA"),  # type: ignore[arg-type]
                billed_amount=float(ln.get("billed_amount", 100.0)),
            )
            for ln in case["lines"]
        ]
        res = engine.adjudicate(lines, include_bypassed=False)

        # Signature of actual fired edits: (edit_type, hcpcs_code, paired_code_or_none)
        actual_set = {
            (e.edit_type, e.hcpcs_code, e.paired_code or "", e.indicator)
            for e in res.edits_fired
        }
        expected_set = {
            (exp["edit_type"], exp["hcpcs_code"].upper(), (exp.get("paired_code") or "").upper(), int(exp["indicator"]))
            for exp in case["expected_edits"]
        }

        # Version check if specified
        expected_qtr = case.get("expected_quarter")
        if expected_qtr:
            version_checks_total += 1
            if expected_qtr in res.quarters_used:
                version_checks_passed += 1
            else:
                mismatches.append({
                    "case_id": case["case_id"],
                    "category": cat,
                    "reason": f"Expected quarter {expected_qtr}, got {res.quarters_used}",
                })

        if not expected_set and not actual_set:
            tn += 1
            cat_stats[cat]["tn"] += 1
        else:
            case_tp = len(actual_set & expected_set)
            case_fp = len(actual_set - expected_set)
            case_fn = len(expected_set - actual_set)
            tp += case_tp
            fp += case_fp
            fn += case_fn
            cat_stats[cat]["tp"] += case_tp
            cat_stats[cat]["fp"] += case_fp
            cat_stats[cat]["fn"] += case_fn
            if case_fp > 0 or case_fn > 0:
                mismatches.append({
                    "case_id": case["case_id"],
                    "category": cat,
                    "description": case.get("description", ""),
                    "expected": sorted(list(expected_set)),
                    "actual": sorted(list(actual_set)),
                })

    def metrics(t_p: int, f_p: int, f_n: int, t_n: int) -> dict[str, float]:
        prec = t_p / (t_p + f_p) if (t_p + f_p) > 0 else 1.0
        rec = t_p / (t_p + f_n) if (t_p + f_n) > 0 else 1.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        total = t_p + f_p + f_n + t_n
        acc = (t_p + t_n) / total if total > 0 else 1.0
        return {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "accuracy": round(acc, 4),
        }

    overall = metrics(tp, fp, fn, tn)
    by_category = {
        cat: {
            "cases": st["cases"],
            "tp": st["tp"],
            "fp": st["fp"],
            "fn": st["fn"],
            "tn": st["tn"],
            **metrics(st["tp"], st["fp"], st["fn"], st["tn"]),
        }
        for cat, st in sorted(cat_stats.items())
    }

    return {
        "total_cases": len(cases),
        "confusion_matrix": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "overall": overall,
        "temporal_version_accuracy": {
            "passed": version_checks_passed,
            "total": version_checks_total,
            "accuracy": round(version_checks_passed / version_checks_total, 4) if version_checks_total else 1.0,
        },
        "by_category": by_category,
        "mismatches": mismatches,
    }
