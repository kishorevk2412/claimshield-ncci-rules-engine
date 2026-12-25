"""Native CMS NCCI PTP/MUE parser & DE-SynPUF synthetic claims mapper.

Supports BOTH:
  1. Official CMS NCCI PTP TSV/TXT/CSV/ZIP files (Practitioner & Hospital Outpatient)
     and CMS NCCI MUE CSV/TXT/ZIP files (Practitioner, OPH, DME) dropped into `data/`.
  2. Official CMS DE-SynPUF Carrier & Outpatient Claims CSV schema, with documented
     date-of-service shifting (2008-2010 -> 2025-2026 NCCI quarters) and transparent
     synthetic augmentation for fields absent in DE-SynPUF (units, modifiers, setting).
"""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Iterator

from .models import (
    ClaimLine,
    MUERule,
    PTPRule,
    SettingType,
    parse_yyyymmdd,
)


def _open_text_stream(path: Path) -> io.TextIOBase:
    """Open plain text/CSV/TSV or the first tabular member inside a ZIP archive."""
    if path.suffix.lower() == ".zip":
        zf = zipfile.ZipFile(path, "r")
        candidates = [
            n for n in zf.namelist()
            if n.lower().endswith((".csv", ".txt", ".tsv")) and not n.startswith("__MACOSX")
        ]
        if not candidates:
            zf.close()
            raise ValueError(f"No CSV/TXT/TSV table found inside archive: {path}")
        raw = zf.open(candidates[0], "r")
        return io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace")
    return path.open("r", encoding="utf-8-sig", errors="replace")


def _detect_delimiter(sample_line: str) -> str:
    if "\t" in sample_line:
        return "\t"
    if "|" in sample_line:
        return "|"
    return ","


def load_ptp_file(
    path: str | Path,
    setting: SettingType = "PRA",
    quarter: str = "",
    source: str = "CMS_NCCI",
) -> list[PTPRule]:
    """Parse a CMS NCCI PTP file (CSV, TSV, TXT, or ZIP) into PTPRule records.

    Handles both canonical CMS header names (Column 1, Column 2, Effective Date,
    Deletion Date, Modifier Indicator, PTP Edit Rationale) and compact snake_case
    headers used in our curated multi-quarter repository tables.
    """
    p = Path(path)
    rules: list[PTPRule] = []
    with _open_text_stream(p) as fh:
        # Skip CMS copyright/banner lines before the actual header row
        header_line: str | None = None
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if ("column 1" in low and "column 2" in low) or ("col1_code" in low and "col2_code" in low):
                header_line = stripped
                break
        if header_line is None:
            raise ValueError(f"Could not locate PTP header row in {p}")

        delim = _detect_delimiter(header_line)
        headers = [h.strip().lower() for h in next(csv.reader([header_line], delimiter=delim))]
        reader = csv.reader(fh, delimiter=delim)

        def col_idx(*names: str) -> int | None:
            for nm in names:
                for i, h in enumerate(headers):
                    if nm in h:
                        return i
            return None

        i_id = col_idx("rule_id")
        i_c1 = col_idx("col1_code", "column 1")
        i_c2 = col_idx("col2_code", "column 2")
        i_eff = col_idx("effective_date", "effective")
        i_del = col_idx("deletion_date", "deletion")
        i_mod = col_idx("modifier_indicator", "modifier")
        i_rat = col_idx("rationale", "ptp edit rationale")
        i_set = col_idx("setting")
        i_qtr = col_idx("quarter")

        if i_c1 is None or i_c2 is None or i_eff is None or i_mod is None:
            raise ValueError(f"Missing required PTP columns in {p}: {headers}")

        for idx, row in enumerate(reader, start=1):
            if len(row) <= max(i_c1, i_c2, i_eff, i_mod):
                continue
            c1 = row[i_c1].strip().upper()
            c2 = row[i_c2].strip().upper()
            if not c1 or not c2:
                continue
            eff = parse_yyyymmdd(row[i_eff])
            if eff is None:
                continue
            dele = parse_yyyymmdd(row[i_del]) if i_del is not None and i_del < len(row) else None
            mod_raw = row[i_mod].strip()
            mod_ind = int(mod_raw) if mod_raw.isdigit() else 9
            rat = row[i_rat].strip() if i_rat is not None and i_rat < len(row) else "1"
            row_setting: SettingType = setting
            if i_set is not None and i_set < len(row) and row[i_set].strip().upper() in {"PRA", "OPH"}:
                row_setting = row[i_set].strip().upper()  # type: ignore[assignment]
            row_qtr = (row[i_qtr].strip().upper() if i_qtr is not None and i_qtr < len(row) else quarter) or quarter
            rule_id = (
                row[i_id].strip()
                if i_id is not None and i_id < len(row) and row[i_id].strip()
                else f"PTP-{row_setting}-{row_qtr}-{idx:06d}"
            )
            rules.append(
                PTPRule(
                    rule_id=rule_id,
                    col1_code=c1,
                    col2_code=c2,
                    effective_date=eff,
                    deletion_date=dele,
                    modifier_indicator=mod_ind,
                    setting=row_setting,
                    rationale=rat,
                    quarter=row_qtr,
                    source=source,
                )
            )
    return rules


def load_mue_file(
    path: str | Path,
    setting: SettingType = "PRA",
    quarter: str = "",
    default_effective_date: int = 20250101,
    source: str = "CMS_NCCI",
) -> list[MUERule]:
    """Parse a CMS NCCI MUE file (CSV, TSV, TXT, or ZIP) into MUERule records."""
    p = Path(path)
    rules: list[MUERule] = []
    with _open_text_stream(p) as fh:
        header_line: str | None = None
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if ("hcpcs" in low or "cpt" in low) and ("mue" in low):
                header_line = stripped
                break
        if header_line is None:
            raise ValueError(f"Could not locate MUE header row in {p}")

        delim = _detect_delimiter(header_line)
        headers = [h.strip().lower() for h in next(csv.reader([header_line], delimiter=delim))]
        reader = csv.reader(fh, delimiter=delim)

        def col_idx(*names: str) -> int | None:
            for nm in names:
                for i, h in enumerate(headers):
                    if nm in h:
                        return i
            return None

        i_id = col_idx("rule_id")
        i_code = col_idx("hcpcs_code", "hcpcs/cpt", "hcpcs", "cpt")
        i_val = col_idx("mue_value", "mue values", "mue value", "mue")
        i_mai = col_idx("adjudication_indicator", "adjudication indicator", "mai")
        i_eff = col_idx("effective_date", "effective")
        i_del = col_idx("deletion_date", "deletion")
        i_rat = col_idx("rationale", "mue rationale")
        i_set = col_idx("setting")
        i_qtr = col_idx("quarter")

        if i_code is None or i_val is None or i_mai is None:
            raise ValueError(f"Missing required MUE columns in {p}: {headers}")

        for idx, row in enumerate(reader, start=1):
            if len(row) <= max(i_code, i_val, i_mai):
                continue
            code = row[i_code].strip().upper()
            if not code:
                continue
            val_s = row[i_val].strip()
            if not val_s.isdigit():
                continue
            mue_val = int(val_s)
            mai_s = row[i_mai].strip().split(" ")[0]
            mai = int(mai_s) if mai_s.isdigit() else 1
            eff = parse_yyyymmdd(row[i_eff]) if i_eff is not None and i_eff < len(row) else default_effective_date
            if eff is None:
                eff = default_effective_date
            dele = parse_yyyymmdd(row[i_del]) if i_del is not None and i_del < len(row) else None
            rat = row[i_rat].strip() if i_rat is not None and i_rat < len(row) else "5"
            row_setting: SettingType = setting
            if i_set is not None and i_set < len(row) and row[i_set].strip().upper() in {"PRA", "OPH", "DME"}:
                row_setting = row[i_set].strip().upper()  # type: ignore[assignment]
            row_qtr = (row[i_qtr].strip().upper() if i_qtr is not None and i_qtr < len(row) else quarter) or quarter
            rule_id = (
                row[i_id].strip()
                if i_id is not None and i_id < len(row) and row[i_id].strip()
                else f"MUE-{row_setting}-{row_qtr}-{idx:06d}"
            )
            rules.append(
                MUERule(
                    rule_id=rule_id,
                    hcpcs_code=code,
                    mue_value=mue_val,
                    adjudication_indicator=mai,
                    setting=row_setting,
                    effective_date=eff,
                    deletion_date=dele,
                    rationale=rat,
                    quarter=row_qtr,
                    source=source,
                )
            )
    return rules


def load_claims_csv(path: str | Path) -> list[ClaimLine]:
    """Load normalized claim lines CSV (matches our DE-SynPUF-mapped schema)."""
    return list(iter_claims_csv(path))


def iter_claims_csv(path: str | Path) -> Iterator[ClaimLine]:
    """Stream normalized claim lines from CSV to keep memory footprint low."""
    p = Path(path)
    with p.open("r", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            mods_raw = (row.get("modifiers") or "").strip()
            mods = tuple(m.strip().upper() for m in mods_raw.split("|") if m.strip()) if mods_raw else ()
            dos = parse_yyyymmdd(row["date_of_service"])
            if dos is None:
                continue
            setting_s = (row.get("setting") or "PRA").strip().upper()
            setting: SettingType = setting_s if setting_s in {"PRA", "OPH", "DME"} else "PRA"  # type: ignore[assignment]
            yield ClaimLine(
                claim_id=row["claim_id"].strip(),
                line_num=int(row["line_num"]),
                bene_id=row["bene_id"].strip(),
                provider_id=row.get("provider_id", "PRV00001").strip(),
                date_of_service=dos,
                hcpcs_code=row["hcpcs_code"].strip().upper(),
                modifiers=mods,
                units=int(row.get("units", 1) or 1),
                setting=setting,
                billed_amount=float(row.get("billed_amount", 0.0) or 0.0),
                place_of_service=row.get("place_of_service", "11").strip(),
            )


def map_desynpuf_carrier_row(
    row: dict[str, str],
    year_shift: int = 17,
    default_setting: SettingType = "PRA",
) -> list[ClaimLine]:
    """Convert a raw CMS DE-SynPUF Carrier Claims row (2008-2010) to normalized ClaimLines.

    Documented DE-SynPUF mapping & synthetic field defaults:
      - DESYNPUF_ID -> bene_id
      - CLM_ID -> claim_id
      - CLM_FROM_DT (2008-2010) -> shifted by +year_shift years (default +17: 2008->2025,
        2009->2026) so dates align onto current NCCI quarters.
      - HCPCS_CD_1..13 -> expanded into individual ClaimLine records.
      - Missing fields in DE-SynPUF (units, modifiers, setting) default to units=1,
        modifiers=(), setting=default_setting unless augmented columns are present.
    """
    bene_id = row.get("DESYNPUF_ID", "").strip()
    claim_id = row.get("CLM_ID", "").strip()
    raw_dt = parse_yyyymmdd(row.get("CLM_FROM_DT"))
    if not raw_dt:
        return []
    y, rem = divmod(raw_dt, 10000)
    m, d = divmod(rem, 100)
    # Handle Feb 29 safely when shifting years
    if m == 2 and d == 29:
        d = 28
    shifted_dt = (y + year_shift) * 10000 + m * 100 + d

    lines: list[ClaimLine] = []
    for slot in range(1, 14):
        code = (row.get(f"HCPCS_CD_{slot}") or "").strip().upper()
        if not code:
            continue
        prov = (row.get(f"PRF_PHYSN_NPI_{slot}") or row.get("AT_PHYSN_NPI") or "NPI0000000").strip()
        pmt = float(row.get(f"LINE_NCH_PMT_AMT_{slot}") or 0.0)
        lines.append(
            ClaimLine(
                claim_id=claim_id,
                line_num=slot,
                bene_id=bene_id,
                provider_id=prov,
                date_of_service=shifted_dt,
                hcpcs_code=code,
                modifiers=(),
                units=1,
                setting=default_setting,
                billed_amount=pmt,
                place_of_service="11" if default_setting == "PRA" else "22",
            )
        )
    return lines
