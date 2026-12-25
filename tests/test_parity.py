"""Parity tests proving zero-allocation fast stream matches full explainable engine."""

from __future__ import annotations

import time
from collections import defaultdict

from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.models import encode_modifiers


def test_fast_stream_matches_full_explainable_engine_on_ptp_and_mue():
    _, eng, _, claims = build_default_app_state()
    res = eng.adjudicate(claims, include_bypassed=False)

    full_ptp = sum(1 for e in res.edits_fired if e.edit_type == "PTP")
    full_mue_groups = {
        (e.bene_id, e.date_of_service, e.hcpcs_code, e.line_num if e.indicator == 1 else 0)
        for e in res.edits_fired
        if e.edit_type == "MUE"
    }
    full_byp = res.bypassed_count

    groups = defaultdict(list)
    for ln in claims:
        groups[(ln.bene_id, ln.date_of_service, ln.setting)].append(ln)
    dos_arr, codes, units_arr, mod_masks, settings, offs = [], [], [], [], [], [0]
    for grp in groups.values():
        for ln in grp:
            dos_arr.append(ln.date_of_service)
            codes.append(ln.hcpcs_code)
            units_arr.append(ln.units)
            mod_masks.append(encode_modifiers(ln.modifiers))
            settings.append(ln.setting)
        offs.append(len(codes))

    t0 = time.perf_counter()
    n_proc, fast_ptp, fast_mue, fast_byp = eng.adjudicate_stream_fast(
        dos_arr, codes, units_arr, mod_masks, offs, settings
    )
    _ = time.perf_counter() - t0

    assert n_proc == len(claims)
    assert fast_ptp == full_ptp
    assert fast_byp == full_byp
    assert fast_mue == len(full_mue_groups)
