"""1-command CLI to validate, checksum, manifest & ingest real official CMS NCCI + DE-SynPUF files.

Usage:
    1. Manually download official CMS NCCI PTP/MUE ZIPs (after accepting CMS/AMA clickwrap):
         - https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits/medicare-ncci-procedure-procedure-ptp-edits
         - https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits/medicare-ncci-medically-unlikely-edits-mues
       And optionally DE-SynPUF Carrier Claims CSV/ZIP from cms.gov.
    2. Place files into `data/raw_cms/`.
    3. Run:
         python scripts/ingest_real_cms.py --input-dir data/raw_cms --quarter 2026Q1
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ncci_engine.data_loader import load_mue_file, load_ptp_file, map_desynpuf_carrier_row


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_setting(name: str) -> str:
    low = name.lower()
    if "dme" in low:
        return "DME"
    if "oph" in low or "outpatient" in low or "hospital" in low:
        return "OPH"
    return "PRA"


def ingest_directory(input_dir: Path, out_dir: Path, quarter: str, year_shift: int = 17) -> dict:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "quarter": quarter.upper(),
        "input_dir": str(input_dir),
        "files_processed": [],
        "total_ptp_rules": 0,
        "total_mue_rules": 0,
        "total_claim_lines": 0,
    }

    for fp in sorted(input_dir.iterdir()):
        if not fp.is_file() or fp.suffix.lower() not in {".zip", ".csv", ".tsv", ".txt"}:
            continue
        low = fp.name.lower()
        digest = sha256_file(fp)
        setting = _normalize_setting(low)

        if "mue" in low:
            rules = load_mue_file(fp, setting=setting, quarter=quarter, source="CMS_NCCI_OFFICIAL")  # type: ignore[arg-type]
            dest = out_dir / f"mue_{quarter}_{setting}_official.csv"
            with dest.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["rule_id", "hcpcs_code", "setting", "mue_value", "adjudication_indicator", "effective_date", "deletion_date", "rationale", "quarter"])
                for r in rules:
                    w.writerow([r.rule_id, r.hcpcs_code, r.setting, r.mue_value, r.adjudication_indicator, r.effective_date, r.deletion_date or "*", r.rationale, r.quarter])
            manifest["total_mue_rules"] += len(rules)
            manifest["files_processed"].append({"file": fp.name, "type": "MUE", "setting": setting, "rows": len(rules), "sha256": digest[:16], "output": dest.name})

        elif "ptp" in low or "cci" in low:
            rules = load_ptp_file(fp, setting=setting if setting != "DME" else "PRA", quarter=quarter, source="CMS_NCCI_OFFICIAL")  # type: ignore[arg-type]
            dest = out_dir / f"ptp_{quarter}_{setting}_official.csv"
            with dest.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["rule_id", "col1_code", "col2_code", "setting", "effective_date", "deletion_date", "modifier_indicator", "rationale", "quarter"])
                for r in rules:
                    w.writerow([r.rule_id, r.col1_code, r.col2_code, r.setting, r.effective_date, r.deletion_date or "*", r.modifier_indicator, r.rationale, r.quarter])
            manifest["total_ptp_rules"] += len(rules)
            manifest["files_processed"].append({"file": fp.name, "type": "PTP", "setting": setting, "rows": len(rules), "sha256": digest[:16], "output": dest.name})

        elif "synpuf" in low or "carrier" in low:
            dest = out_dir / f"desynpuf_mapped_{fp.stem}.csv"
            line_count = 0
            with fp.open("r", encoding="utf-8-sig") as inf, dest.open("w", newline="", encoding="utf-8") as outf:
                reader = csv.DictReader(inf)
                writer = csv.writer(outf)
                writer.writerow(["claim_id", "line_num", "bene_id", "provider_id", "date_of_service", "hcpcs_code", "modifiers", "units", "setting", "billed_amount", "place_of_service"])
                for row in reader:
                    for ln in map_desynpuf_carrier_row(row, year_shift=year_shift, default_setting="PRA"):
                        writer.writerow([ln.claim_id, ln.line_num, ln.bene_id, ln.provider_id, ln.date_of_service, ln.hcpcs_code, "|".join(ln.modifiers), ln.units, ln.setting, ln.billed_amount, ln.place_of_service])
                        line_count += 1
            manifest["total_claim_lines"] += line_count
            manifest["files_processed"].append({"file": fp.name, "type": "DE_SYNPUF", "setting": "PRA", "rows": line_count, "year_shift": year_shift, "sha256": digest[:16], "output": dest.name})

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Ingest official CMS NCCI PTP/MUE & DE-SynPUF files into ClaimShield")
    ap.add_argument("--input-dir", type=Path, default=ROOT / "data" / "raw_cms")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "data" / "official_ingested")
    ap.add_argument("--quarter", type=str, default="2026Q1")
    ap.add_argument("--year-shift", type=int, default=17)
    args = ap.parse_args()
    m = ingest_directory(args.input_dir, args.out_dir, args.quarter, args.year_shift)
    print(json.dumps(m, indent=2))


if __name__ == "__main__":
    main()
