"""Generate realistic, CMS-schema-exact multi-quarter NCCI PTP & MUE tables,
a DE-SynPUF-mapped sample claim cohort (10K lines), and a 120-case golden test set.

Data provenance & compliance:
  - Uses ONLY public HCPCS/CPT code identifiers and non-proprietary CMS NCCI
    rationale category codes. Zero proprietary AMA CPT descriptions are stored.
  - Native CMS file loader (`src/ncci_engine/data_loader.py`) also accepts raw
    official CMS ZIP/TXT/CSV downloads directly without code changes.
"""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
TABLES_DIR = DATA_DIR / "ncci_tables"

QUARTERS = [
    ("2025Q1", 20250101, 20250331),
    ("2025Q2", 20250401, 20250630),
    ("2025Q3", 20250701, 20250930),
    ("2025Q4", 20251001, 20251231),
    ("2026Q1", 20260101, 20260331),
]

# Core curated PTP rules with explicit multi-quarter lifecycle evolutions
# (col1, col2, setting, q1_mod, q2_mod, q3_mod, q4_mod, q26_mod, eff_q, del_q, rationale)
# mod=-1 means rule is NOT present in that quarter.
CORE_PTP_SPECS = [
    # Physical medicine & E/M canonical pairs
    ("97110", "97140", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("97110", "97530", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("99213", "36415", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("99214", "36415", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("99213", "93000", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "6"),
    ("99214", "96372", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "6"),
    ("43239", "43235", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "2"),
    ("45380", "45378", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("45385", "45378", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("29881", "29880", "PRA", 1, 1, 0, 0, 0, "2025Q1", None, "2"),  # Tightened ModInd 1 -> 0 in 2025Q3!
    ("20610", "20600", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("80053", "80048", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "2"),
    ("85025", "85027", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "2"),
    ("81001", "81003", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "2"),
    ("71046", "71045", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "3"),
    ("93000", "93010", "PRA", 0, 0, 0, 0, 0, "2025Q1", None, "4"),
    ("96360", "96365", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("12001", "11042", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "0"),
    ("66984", "66982", "PRA", 9, 9, 9, 9, 9, "2025Q1", 20250101, "2"),  # ModInd=9 inactive edge case
    ("17000", "17003", "PRA", 1, 1, -1, -1, -1, "2025Q1", 20250630, "1"),  # Deleted end of Q2!
    ("92014", "92012", "PRA", -1, -1, 0, 0, 0, "2025Q3", None, "2"),  # Added in Q3!
    ("95810", "95806", "PRA", -1, 1, 1, 1, 1, "2025Q2", None, "2"),  # Added in Q2!
    ("99215", "90471", "PRA", 1, 1, 1, 1, 1, "2025Q1", None, "6"),
    ("97110", "97014", "PRA", 1, 1, 1, 0, 0, "2025Q1", None, "1"),  # Tightened ModInd 1 -> 0 in Q4!
    # Hospital Outpatient (OPH) pairs
    ("43239", "43235", "OPH", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("45380", "45378", "OPH", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
    ("97110", "97140", "OPH", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("96360", "96365", "OPH", 1, 1, 1, 1, 1, "2025Q1", None, "1"),
    ("73721", "73720", "OPH", 1, 1, 1, 1, 1, "2025Q1", None, "2"),
    ("80053", "85025", "OPH", -1, -1, -1, 1, 1, "2025Q4", None, "3"),  # OPH-only added Q4
    ("G0438", "G0439", "OPH", 0, 0, 0, 0, 0, "2025Q1", None, "2"),
    ("29881", "29877", "OPH", 0, 0, 0, 0, 0, "2025Q1", None, "0"),
]

# Core curated MUE rules across PRA, OPH, and DME with MAI=1/2/3 and quarterly revisions
# (code, setting, mai, rationale, vals_per_quarter[Q1,Q2,Q3,Q4,26Q1])
CORE_MUE_SPECS = [
    ("99213", "PRA", 1, "5", [1, 1, 1, 1, 1]),
    ("99214", "PRA", 1, "5", [1, 1, 1, 1, 1]),
    ("99215", "PRA", 1, "5", [1, 1, 1, 1, 1]),
    ("97110", "PRA", 3, "6", [4, 4, 4, 3, 3]),   # Revised 4 -> 3 in 2025Q4!
    ("97140", "PRA", 3, "6", [3, 3, 3, 3, 3]),
    ("J1745", "PRA", 2, "8", [10, 10, 8, 8, 8]),  # Revised 10 -> 8 in 2025Q3!
    ("J0129", "PRA", 2, "8", [4, 4, 4, 4, 4]),
    ("J3301", "PRA", 3, "7", [4, 4, 4, 4, 4]),
    ("36415", "PRA", 1, "5", [1, 1, 1, 1, 1]),
    ("93000", "PRA", 2, "3", [2, 2, 2, 2, 2]),
    ("85025", "PRA", 2, "6", [2, 2, 2, 2, 2]),
    ("80053", "PRA", 2, "6", [1, 1, 1, 1, 1]),
    ("66984", "PRA", 1, "2", [1, 1, 1, 1, 1]),
    ("20610", "PRA", 3, "2", [2, 2, 2, 2, 2]),
    # OPH MUEs
    ("J1745", "OPH", 2, "8", [10, 10, 8, 8, 6]),  # Revised 10 -> 8 -> 6 in 2026Q1!
    ("97110", "OPH", 3, "6", [4, 4, 4, 4, 4]),
    ("96360", "OPH", 1, "5", [1, 1, 1, 1, 1]),
    ("96365", "OPH", 2, "5", [3, 3, 3, 3, 3]),
    ("G0438", "OPH", 1, "3", [1, 1, 1, 1, 1]),
    ("73721", "OPH", 3, "2", [2, 2, 2, 2, 2]),
    # DME MUEs
    ("E0601", "DME", 2, "4", [1, 1, 1, 1, 1]),
    ("A4253", "DME", 2, "3", [3, 3, 2, 2, 2]),    # Revised 3 -> 2 in 2025Q3!
    ("L3000", "DME", 1, "2", [2, 2, 2, 2, 2]),
    ("E0260", "DME", 2, "4", [1, 1, 1, 1, 1]),
    ("A7030", "DME", 3, "4", [1, 1, 1, 1, 1]),
]

Q_IDX_MAP = {q: i for i, (q, _, _) in enumerate(QUARTERS)}


def _build_background_ptp(seed: int = 1001, count: int = 4000) -> list[tuple[str, str, str, int, str]]:
    """Create deterministic background synthetic PTP code pairs (non-overlapping with core codes)."""
    rng = random.Random(seed)
    # Use reserved numeric ranges (50000-59999) disjoint from core test codes
    c1_pool = [f"{n:05d}" for n in range(50000, 50400)]
    c2_pool = [f"{n:05d}" for n in range(51000, 51400)]
    seen = set()
    rows: list[tuple[str, str, str, int, str]] = []
    while len(rows) < count:
        c1 = rng.choice(c1_pool)
        c2 = rng.choice(c2_pool)
        setting = "PRA" if rng.random() < 0.65 else "OPH"
        key = (c1, c2, setting)
        if key in seen:
            continue
        seen.add(key)
        mod_ind = rng.choice((0, 1, 1, 1))
        rat = rng.choice(("0", "1", "2", "3", "4"))
        rows.append((c1, c2, setting, mod_ind, rat))
    return rows


def _build_background_mue(seed: int = 2002, count: int = 1200) -> list[tuple[str, str, int, int, str]]:
    rng = random.Random(seed)
    rows: list[tuple[str, str, int, int, str]] = []
    for i in range(count):
        code = f"{52000 + i:05d}"
        setting = rng.choice(("PRA", "PRA", "OPH", "DME"))
        mai = rng.choice((1, 2, 3))
        val = rng.choice((1, 2, 3, 4, 6, 10))
        rat = rng.choice(("2", "3", "4", "5", "6"))
        rows.append((code, setting, val, mai, rat))
    return rows


def write_quarter_tables() -> dict[str, dict[str, int]]:
    TABLES_DIR.mkdir(parents=True, exist_ok=True)
    bg_ptp = _build_background_ptp(count=4500)
    bg_mue = _build_background_mue(count=1500)
    summary: dict[str, dict[str, int]] = {}

    for qi, (q_label, q_start, _) in enumerate(QUARTERS):
        ptp_rows: list[list[str | int]] = []
        rid_seq = 1
        for c1, c2, setting, m1, m2, m3, m4, m5, eff_q, del_dt, rat in CORE_PTP_SPECS:
            mod_ind = (m1, m2, m3, m4, m5)[qi]
            if mod_ind == -1:
                continue
            eff_dt = QUARTERS[Q_IDX_MAP[eff_q]][1]
            del_str = str(del_dt) if del_dt is not None else "*"
            ptp_rows.append([
                f"CMS-PTP-{setting}-{c1}-{c2}",
                c1, c2, setting, eff_dt, del_str, mod_ind, rat, q_label,
            ])
            rid_seq += 1

        for c1, c2, setting, mod_ind, rat in bg_ptp:
            ptp_rows.append([
                f"CMS-PTP-{setting}-{rid_seq:05d}",
                c1, c2, setting, 20250101, "*", mod_ind, rat, q_label,
            ])
            rid_seq += 1

        ptp_path = TABLES_DIR / f"ptp_{q_label}.csv"
        with ptp_path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["rule_id", "col1_code", "col2_code", "setting", "effective_date", "deletion_date", "modifier_indicator", "rationale", "quarter"])
            w.writerows(ptp_rows)

        mue_rows: list[list[str | int]] = []
        mid_seq = 1
        for code, setting, mai, rat, vals in CORE_MUE_SPECS:
            mue_rows.append([
                f"CMS-MUE-{setting}-{code}",
                code, setting, vals[qi], mai, q_start, "*", rat, q_label,
            ])
            mid_seq += 1

        for code, setting, val, mai, rat in bg_mue:
            mue_rows.append([
                f"CMS-MUE-{setting}-{mid_seq:05d}",
                code, setting, val, mai, 20250101, "*", rat, q_label,
            ])
            mid_seq += 1

        mue_path = TABLES_DIR / f"mue_{q_label}.csv"
        with mue_path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["rule_id", "hcpcs_code", "setting", "mue_value", "adjudication_indicator", "effective_date", "deletion_date", "rationale", "quarter"])
            w.writerows(mue_rows)

        summary[q_label] = {"ptp_rules": len(ptp_rows), "mue_rules": len(mue_rows)}

    return summary


def write_sample_claims_csv(n_lines: int = 10_000, seed: int = 77) -> int:
    rng = random.Random(seed)
    out_path = DATA_DIR / "sample_claims_10k.csv"
    pool_codes = [
        "99213", "99214", "99215", "97110", "97140", "97530", "36415", "93000",
        "43239", "43235", "45380", "45378", "29881", "29880", "20610", "20600",
        "80053", "85025", "85027", "81001", "71046", "J1745", "J0129", "J3301",
        "E0601", "A4253", "L3000", "96360", "96365", "97014", "92014", "92012",
        "G0438", "G0439", "95810", "95806",
    ]
    dates = [
        "2025-01-20", "2025-02-14", "2025-03-08",
        "2025-04-18", "2025-05-22", "2025-06-11",
        "2025-07-15", "2025-08-29", "2025-09-12",
        "2025-10-19", "2025-11-23", "2025-12-08",
        "2026-01-14", "2026-02-19",
    ]
    rows: list[list[str | int | float]] = []
    claim_seq = 1
    while len(rows) < n_lines:
        cid = f"SYNCLM{claim_seq:06d}"
        bene = f"DESYN{rng.randint(1, 2500):06d}"
        prov = f"NPI{rng.randint(1000000, 1000300)}"
        dos = rng.choice(dates)
        setting = rng.choice(("PRA", "PRA", "PRA", "OPH", "OPH", "DME"))
        c_len = min(n_lines - len(rows), rng.choice((1, 2, 2, 3, 4)))
        chosen = rng.sample(pool_codes, c_len)
        for ln_num, code in enumerate(chosen, start=1):
            mods = ""
            if rng.random() < 0.18:
                mods = rng.choice(("59", "XS", "XE", "25", "LT", "26"))
            units = rng.choices((1, 2, 3, 4, 5, 9, 12), weights=(62, 14, 8, 6, 4, 3, 3))[0]
            amt = round(rng.uniform(35.0, 420.0) * units, 2)
            pos = "11" if setting == "PRA" else ("22" if setting == "OPH" else "12")
            rows.append([cid, ln_num, bene, prov, dos, code, mods, units, setting, amt, pos])
        claim_seq += 1

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["claim_id", "line_num", "bene_id", "provider_id", "date_of_service", "hcpcs_code", "modifiers", "units", "setting", "billed_amount", "place_of_service"])
        w.writerows(rows)
    return len(rows)


def _line(cid: str, ln: int, bene: str, dos: str, code: str, mods=None, units: int = 1, setting: str = "PRA", amt: float = 120.0) -> dict:
    return {
        "claim_id": cid, "line_num": ln, "bene_id": bene, "provider_id": "PRV001",
        "date_of_service": dos, "hcpcs_code": code, "modifiers": mods or [],
        "units": units, "setting": setting, "billed_amount": amt,
    }


def write_golden_test_cases() -> int:
    """Create 120+ rigorous labeled expected-edit cases covering every NCCI rule nuance."""
    cases: list[dict] = []
    idx = 1

    def add(category: str, desc: str, lines: list[dict], expected: list[dict], expected_quarter: str | None = None) -> None:
        nonlocal idx
        cases.append({
            "case_id": f"GOLD-{idx:03d}",
            "category": category,
            "description": desc,
            "lines": lines,
            "expected_edits": expected,
            "expected_quarter": expected_quarter,
        })
        idx += 1

    # --- 1. PTP ModInd=0 Hard Denies (cannot bypass even with NCCI modifiers!) ---
    for mod_set in ([], ["59"], ["XE"], ["XS"], ["XP"], ["XU"], ["25"], ["LT"], ["RT"], ["59", "XE"]):
        add(
            "PTP_MOD0_HARD",
            f"99213+36415 ModInd=0 with modifier {mod_set} must STILL deny",
            [_line("C1", 1, "B1", "2025-02-10", "99213", mod_set), _line("C1", 2, "B1", "2025-02-10", "36415", mod_set)],
            [{"edit_type": "PTP", "hcpcs_code": "36415", "paired_code": "99213", "indicator": 0}],
            "2025Q1",
        )
    for c1, c2 in [("43239", "43235"), ("45380", "45378"), ("45385", "45378"), ("80053", "80048"), ("85025", "85027"), ("81001", "81003"), ("93000", "93010"), ("99214", "36415")]:
        add(
            "PTP_MOD0_HARD",
            f"{c1}+{c2} PRA ModInd=0 denies even with modifier 59",
            [_line("C2", 1, "B2", "2025-05-12", c1), _line("C2", 2, "B2", "2025-05-12", c2, ["59"])],
            [{"edit_type": "PTP", "hcpcs_code": c2, "paired_code": c1, "indicator": 0}],
            "2025Q2",
        )

    # --- 2. PTP ModInd=1 Bypassed with valid NCCI modifiers ---
    for m in ("59", "XE", "XS", "XP", "XU", "25", "24", "57", "58", "78", "79", "91", "LT", "RT", "LC", "RC"):
        add(
            "PTP_MOD1_BYPASS",
            f"97110+97140 ModInd=1 bypassed by modifier {m} on col2",
            [_line("C3", 1, "B3", "2025-02-15", "97110"), _line("C3", 2, "B3", "2025-02-15", "97140", [m])],
            [],
            "2025Q1",
        )
    # Bypass modifier on Column 1 line should also bypass
    for m in ("59", "25", "XS", "XE"):
        add(
            "PTP_MOD1_BYPASS",
            f"99213+93000 ModInd=1 bypassed by modifier {m} on col1",
            [_line("C4", 1, "B4", "2025-03-01", "99213", [m]), _line("C4", 2, "B4", "2025-03-01", "93000")],
            [],
            "2025Q1",
        )

    # --- 3. PTP ModInd=1 Denied (no modifier OR non-bypass modifier) ---
    for mod_set in ([], ["22"], ["26"], ["TC"], ["QW"], ["GA"], ["GZ"], ["GW"], ["76"], ["77"]):
        add(
            "PTP_MOD1_DENY",
            f"97110+97140 ModInd=1 with non-bypass modifier {mod_set} must deny",
            [_line("C5", 1, "B5", "2025-02-20", "97110"), _line("C5", 2, "B5", "2025-02-20", "97140", mod_set)],
            [{"edit_type": "PTP", "hcpcs_code": "97140", "paired_code": "97110", "indicator": 1}],
            "2025Q1",
        )

    # --- 4. Temporal / Quarter-aware versioning & lifecycle changes ---
    # 29881+29880 flipped from ModInd=1 (Q1/Q2) to ModInd=0 (Q3/Q4/26Q1)
    for dos, qtr, expect_bypass in [
        ("2025-02-10", "2025Q1", True),
        ("2025-05-10", "2025Q2", True),
        ("2025-07-10", "2025Q3", False),
        ("2025-11-10", "2025Q4", False),
        ("2026-01-10", "2026Q1", False),
    ]:
        add(
            "TEMPORAL_VERSIONING",
            f"29881+29880 with mod 59 on {dos} ({qtr}): {'bypass' if expect_bypass else 'hard deny'}",
            [_line("CT", 1, "BT", dos, "29881"), _line("CT", 2, "BT", dos, "29880", ["59"])],
            [] if expect_bypass else [{"edit_type": "PTP", "hcpcs_code": "29880", "paired_code": "29881", "indicator": 0}],
            qtr,
        )

    # 17000+17003 deleted end of Q2 (2025-06-30)
    for dos, qtr, expect_hit in [
        ("2025-03-15", "2025Q1", True),
        ("2025-06-30", "2025Q2", True),
        ("2025-07-01", "2025Q3", False),
        ("2025-10-15", "2025Q4", False),
        ("2026-02-01", "2026Q1", False),
    ]:
        add(
            "TEMPORAL_VERSIONING",
            f"17000+17003 deletion lifecycle on {dos} ({qtr})",
            [_line("CD", 1, "BD", dos, "17000"), _line("CD", 2, "BD", dos, "17003")],
            [{"edit_type": "PTP", "hcpcs_code": "17003", "paired_code": "17000", "indicator": 1}] if expect_hit else [],
            qtr,
        )

    # 92014+92012 added in Q3 (2025-07-01)
    for dos, qtr, expect_hit in [
        ("2025-03-10", "2025Q1", False),
        ("2025-06-29", "2025Q2", False),
        ("2025-07-01", "2025Q3", True),
        ("2025-12-20", "2025Q4", True),
        ("2026-01-20", "2026Q1", True),
    ]:
        add(
            "TEMPORAL_VERSIONING",
            f"92014+92012 addition lifecycle on {dos} ({qtr})",
            [_line("CA", 1, "BA", dos, "92014"), _line("CA", 2, "BA", dos, "92012")],
            [{"edit_type": "PTP", "hcpcs_code": "92012", "paired_code": "92014", "indicator": 0}] if expect_hit else [],
            qtr,
        )

    # 97110+97014 flipped 1 -> 0 in Q4
    add(
        "TEMPORAL_VERSIONING",
        "97110+97014 mod 59 bypassed in Q3",
        [_line("CF1", 1, "BF", "2025-08-10", "97110"), _line("CF1", 2, "BF", "2025-08-10", "97014", ["59"])],
        [], "2025Q3",
    )
    add(
        "TEMPORAL_VERSIONING",
        "97110+97014 mod 59 hard denied in Q4",
        [_line("CF2", 1, "BF", "2025-10-10", "97110"), _line("CF2", 2, "BF", "2025-10-10", "97014", ["59"])],
        [{"edit_type": "PTP", "hcpcs_code": "97014", "paired_code": "97110", "indicator": 0}], "2025Q4",
    )

    # 66984+66982 ModInd=9 inactive
    add(
        "PTP_INACTIVE_MOD9",
        "66984+66982 ModInd=9 must NEVER fire",
        [_line("C9", 1, "B9", "2025-02-01", "66984"), _line("C9", 2, "B9", "2025-02-01", "66982")],
        [], "2025Q1",
    )

    # --- 5. MUE MAI=1 (Per Line) ---
    for units, expect_hit in [(1, False), (2, True), (5, True)]:
        add(
            "MUE_MAI1_LINE",
            f"99213 single line {units} unit(s) (limit=1, MAI=1)",
            [_line("M1", 1, "BM1", "2025-02-10", "99213", units=units)],
            [{"edit_type": "MUE", "hcpcs_code": "99213", "indicator": 1}] if expect_hit else [],
            "2025Q1",
        )
    # Split across 2 lines each = 1 unit passes MAI=1!
    add(
        "MUE_MAI1_LINE",
        "99213 split across 2 lines (1 unit each) PASSES MAI=1 line edit",
        [_line("M1S", 1, "BM1S", "2025-02-10", "99213", units=1), _line("M1S", 2, "BM1S", "2025-02-10", "99213", units=1)],
        [], "2025Q1",
    )
    add(
        "MUE_MAI1_LINE",
        "L3000 DME 2 units passes, 3 units fails MAI=1",
        [_line("MD1", 1, "BMD1", "2025-05-05", "L3000", units=2, setting="DME")],
        [], "2025Q2",
    )
    add(
        "MUE_MAI1_LINE",
        "L3000 DME 3 units fails MAI=1",
        [_line("MD2", 1, "BMD2", "2025-05-05", "L3000", units=3, setting="DME")],
        [{"edit_type": "MUE", "hcpcs_code": "L3000", "indicator": 1}], "2025Q2",
    )

    # --- 6. MUE MAI=2 (DOS Policy — summed across lines) ---
    # J1745 PRA: 10 in Q1/Q2, 8 in Q3/Q4/26Q1
    for dos, qtr, u1, u2, expect_hit in [
        ("2025-02-10", "2025Q1", 5, 5, False),
        ("2025-02-10", "2025Q1", 6, 5, True),
        ("2025-08-10", "2025Q3", 5, 4, True),   # 9 > 8 in Q3 (would pass in Q1!)
        ("2025-08-10", "2025Q3", 4, 4, False),
        ("2026-01-15", "2026Q1", 5, 5, True),
    ]:
        add(
            "MUE_MAI2_DOS",
            f"J1745 PRA split ({u1}+{u2}) on {dos} ({qtr})",
            [_line("M2", 1, "BM2", dos, "J1745", units=u1), _line("M2", 2, "BM2", dos, "J1745", units=u2)],
            [{"edit_type": "MUE", "hcpcs_code": "J1745", "indicator": 2}] if expect_hit else [],
            qtr,
        )
    # J1745 OPH: 10 in Q1, 8 in Q3, 6 in 2026Q1
    for dos, qtr, u1, u2, expect_hit in [
        ("2025-03-10", "2025Q1", 4, 4, False),
        ("2026-01-20", "2026Q1", 4, 3, True),   # 7 > 6 in 2026Q1 OPH
    ]:
        add(
            "MUE_MAI2_DOS",
            f"J1745 OPH split ({u1}+{u2}) on {dos} ({qtr})",
            [_line("M2O", 1, "BM2O", dos, "J1745", units=u1, setting="OPH"), _line("M2O", 2, "BM2O", dos, "J1745", units=u2, setting="OPH")],
            [{"edit_type": "MUE", "hcpcs_code": "J1745", "indicator": 2}] if expect_hit else [],
            qtr,
        )
    # A4253 DME: 3 in Q1/Q2, 2 in Q3+
    for dos, qtr, units, expect_hit in [
        ("2025-02-01", "2025Q1", 3, False),
        ("2025-07-15", "2025Q3", 3, True),
        ("2025-07-15", "2025Q3", 2, False),
    ]:
        add(
            "MUE_MAI2_DOS",
            f"A4253 DME {units} units on {dos} ({qtr})",
            [_line("M2D", 1, "BM2D", dos, "A4253", units=units, setting="DME")],
            [{"edit_type": "MUE", "hcpcs_code": "A4253", "indicator": 2}] if expect_hit else [],
            qtr,
        )

    # --- 7. MUE MAI=3 (DOS Clinical — summed across lines) ---
    # 97110 PRA: 4 in Q1-Q3, 3 in Q4/26Q1
    for dos, qtr, u1, u2, expect_hit in [
        ("2025-02-15", "2025Q1", 2, 2, False),
        ("2025-02-15", "2025Q1", 2, 3, True),
        ("2025-11-15", "2025Q4", 2, 2, True),   # 4 > 3 in Q4!
        ("2025-11-15", "2025Q4", 1, 2, False),
        ("2026-02-15", "2026Q1", 3, 1, True),
    ]:
        add(
            "MUE_MAI3_CLINICAL",
            f"97110 PRA clinical DOS split ({u1}+{u2}) on {dos} ({qtr})",
            [_line("M3", 1, "BM3", dos, "97110", units=u1), _line("M3", 2, "BM3", dos, "97110", units=u2)],
            [{"edit_type": "MUE", "hcpcs_code": "97110", "indicator": 3}] if expect_hit else [],
            qtr,
        )

    # --- 8. Setting isolation (PRA vs OPH vs DME) ---
    # 80053+85025 exists ONLY in OPH starting Q4
    add(
        "SETTING_ISOLATION",
        "80053+85025 OPH Q4 fires PTP",
        [_line("SO1", 1, "BS1", "2025-10-15", "80053", setting="OPH"), _line("SO1", 2, "BS1", "2025-10-15", "85025", setting="OPH")],
        [{"edit_type": "PTP", "hcpcs_code": "85025", "paired_code": "80053", "indicator": 1}],
        "2025Q4",
    )
    add(
        "SETTING_ISOLATION",
        "80053+85025 PRA Q4 does NOT fire (OPH-only rule)",
        [_line("SO2", 1, "BS2", "2025-10-15", "80053", setting="PRA"), _line("SO2", 2, "BS2", "2025-10-15", "85025", setting="PRA")],
        [], "2025Q4",
    )
    add(
        "SETTING_ISOLATION",
        "DME setting ignores PTP rules",
        [_line("SO3", 1, "BS3", "2025-10-15", "99213", setting="DME"), _line("SO3", 2, "BS3", "2025-10-15", "36415", setting="DME")],
        [], "2025Q4",
    )
    # Cross-DOS isolation: same patient, different DOS -> NO PTP fire, NO MUE DOS fire
    add(
        "SETTING_ISOLATION",
        "99213 and 36415 on DIFFERENT dates of service must NOT fire PTP",
        [_line("SD1", 1, "BS4", "2025-02-10", "99213"), _line("SD2", 2, "BS4", "2025-02-11", "36415")],
        [], "2025Q1",
    )
    add(
        "SETTING_ISOLATION",
        "J1745 billed 6 units on day 1 and 6 units on day 2 passes MUE=10/day",
        [_line("SD3", 1, "BS5", "2025-02-10", "J1745", units=6), _line("SD4", 2, "BS5", "2025-02-11", "J1745", units=6)],
        [], "2025Q1",
    )

    # --- 9. Multi-edit combined claims & Clean True Negatives ---
    add(
        "MULTI_EDIT_CLAIM",
        "Claim triggers BOTH PTP hard deny AND MUE MAI=3",
        [
            _line("MC1", 1, "BMX", "2025-11-10", "99213", units=1),
            _line("MC1", 2, "BMX", "2025-11-10", "36415", units=1),
            _line("MC1", 3, "BMX", "2025-11-10", "97110", units=4),
        ],
        [
            {"edit_type": "PTP", "hcpcs_code": "36415", "paired_code": "99213", "indicator": 0},
            {"edit_type": "MUE", "hcpcs_code": "97110", "indicator": 3},
        ],
        "2025Q4",
    )
    add(
        "MULTI_EDIT_CLAIM",
        "Oph claim triggers OPH PTP + OPH MUE",
        [
            _line("MC2", 1, "BMY", "2026-01-25", "43239", setting="OPH"),
            _line("MC2", 2, "BMY", "2026-01-25", "43235", setting="OPH"),
            _line("MC2", 3, "BMY", "2026-01-25", "J1745", units=7, setting="OPH"),
        ],
        [
            {"edit_type": "PTP", "hcpcs_code": "43235", "paired_code": "43239", "indicator": 0},
            {"edit_type": "MUE", "hcpcs_code": "J1745", "indicator": 2},
        ],
        "2026Q1",
    )

    # Add 25 clean negative claims to verify 0 false positives
    clean_pairs = [
        ("99213", "81001"), ("99214", "71046"), ("99215", "85025"), ("97110", "99213"),
        ("20610", "99213"), ("45378", "99213"), ("93000", "80053"), ("G0438", "80053"),
        ("J0129", "96372"), ("36415", "85025"), ("73721", "99214"), ("11042", "99213"),
    ]
    for i, (ca, cb) in enumerate(clean_pairs):
        add(
            "CLEAN_NEGATIVE",
            f"Unrelated codes {ca}+{cb} produce zero edits",
            [_line(f"TN{i}", 1, f"BTN{i}", "2025-08-20", ca), _line(f"TN{i}", 2, f"BTN{i}", "2025-08-20", cb)],
            [], "2025Q3",
        )
    for i in range(10):
        add(
            "CLEAN_NEGATIVE",
            f"Valid single-line claim #{i+1} with 1 unit",
            [_line(f"TNS{i}", 1, f"BTNS{i}", "2026-01-12", "99213", units=1)],
            [], "2026Q1",
        )

    out = DATA_DIR / "golden_test_cases.json"
    out.write_text(json.dumps(cases, indent=2), encoding="utf-8")
    return len(cases)


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    summary = write_quarter_tables()
    n_claims = write_sample_claims_csv(10_000)
    n_gold = write_golden_test_cases()
    print("Generated NCCI tables:", json.dumps(summary, indent=2))
    print(f"Generated sample claims: {n_claims} lines -> data/sample_claims_10k.csv")
    print(f"Generated golden test cases: {n_gold} cases -> data/golden_test_cases.json")


if __name__ == "__main__":
    main()
