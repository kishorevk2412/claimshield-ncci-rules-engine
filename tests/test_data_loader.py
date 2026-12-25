"""Tests for native CMS TSV/CSV/ZIP loaders and DE-SynPUF carrier claims mapper."""

from __future__ import annotations

import zipfile
from pathlib import Path

from ncci_engine.data_loader import load_mue_file, load_ptp_file, map_desynpuf_carrier_row


def test_load_official_cms_tsv_inside_zip(tmp_path: Path):
    tsv_content = (
        "CMS NCCI PTP Copyright Banner Line\n"
        "Column 1\tColumn 2\tEffective Date\tDeletion Date\tModifier Indicator\tPTP Edit Rationale\n"
        "99213\t36415\t20250101\t*\t0\t0\n"
        "97110\t97140\t20250101\t20250630\t1\t1\n"
    )
    zip_path = tmp_path / "ccipra_sample.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("ccipra_sample.txt", tsv_content)

    rules = load_ptp_file(zip_path, setting="PRA", quarter="2025Q1")
    assert len(rules) == 2
    assert rules[0].col1_code == "99213" and rules[0].deletion_date is None
    assert rules[1].deletion_date == 20250630 and rules[1].modifier_indicator == 1


def test_load_official_cms_mue_csv(tmp_path: Path):
    csv_path = tmp_path / "mue_sample.csv"
    csv_path.write_text(
        "Practitioner Services MUE Table\n"
        "HCPCS/CPT Code,Practitioner Services MUE Values,MUE Adjudication Indicator,MUE Rationale\n"
        "J1745,8,2 Date of Service Edit: Policy,8\n"
        "99213,1,1 Line Edit,5\n",
        encoding="utf-8",
    )
    rules = load_mue_file(csv_path, setting="PRA", quarter="2025Q3", default_effective_date=20250701)
    assert len(rules) == 2
    assert rules[0].hcpcs_code == "J1745" and rules[0].mue_value == 8 and rules[0].adjudication_indicator == 2
    assert rules[1].adjudication_indicator == 1


def test_map_desynpuf_carrier_row_shifts_year_cleanly():
    row = {
        "DESYNPUF_ID": "00013D2EFD8E45D1",
        "CLM_ID": "196661176988405",
        "CLM_FROM_DT": "20080229",  # leap day safely mapped to 28!
        "HCPCS_CD_1": "99213",
        "HCPCS_CD_2": "36415",
        "PRF_PHYSN_NPI_1": "1234567890",
        "LINE_NCH_PMT_AMT_1": "85.50",
        "LINE_NCH_PMT_AMT_2": "12.00",
    }
    lines = map_desynpuf_carrier_row(row, year_shift=17, default_setting="PRA")
    assert len(lines) == 2
    assert lines[0].date_of_service == 20250228
    assert lines[0].billed_amount == 85.50
    assert lines[1].hcpcs_code == "36415"
