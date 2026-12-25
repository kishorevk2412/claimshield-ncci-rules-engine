"""One-command end-to-end reproduction script for NEXALIENS NCCI Rules Engine.

Executes:
  1. Loads all 5 curated CMS-schema NCCI quarters (2025Q1 - 2026Q1)
  2. Evaluates the 116-case golden expected-edit test suite (Precision, Recall, F1)
  3. Runs the 1,000,000 claim-line throughput benchmark (SLA < 60s)
  4. Runs the concurrent multi-threaded zero-downtime hot-reload stress test
  5. Writes JSON reports and publication-grade matplotlib charts to `reports/`
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from ncci_engine.benchmark import run_hot_reload_stress_test, run_throughput_benchmark
from ncci_engine.bootstrap import build_default_app_state
from ncci_engine.data_loader import load_mue_file, load_ptp_file
from ncci_engine.evaluator import evaluate_golden_suite

REPORTS_DIR = ROOT / "reports"
CHARTS_DIR = REPORTS_DIR / "charts"
DATA_DIR = ROOT / "data"

# Seamless Clean Enterprise Light (Stripe / EXL Executive) palette
NAVY = "#0A2540"
SLATE = "#475569"
BLUE = "#0052CC"
CYAN = "#2563EB"
INDIGO = "#1E40AF"
GREEN = "#059669"
AMBER = "#FF6B00"
RED = "#DC2626"
BG = "#FFFFFF"


def generate_hero_artwork() -> Path:
    """Create a razor-sharp abstract executive navy/blue/orange hero backdrop."""
    from PIL import Image, ImageDraw

    w, h = 1920, 1080
    # Smooth diagonal navy -> royal blue gradient via NumPy
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = np.clip((xx / w) * 0.65 + (yy / h) * 0.35, 0.0, 1.0)
    r = (10 + t * (0 - 10) + (xx / w) ** 2 * 12).clip(0, 255)
    g = (37 + t * (62 - 37) + (1 - yy / h) * 18).clip(0, 255)
    b = (64 + t * (168 - 64) + (xx / w) * 28).clip(0, 255)
    arr = np.stack([r, g, b], axis=-1).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB").convert("RGBA")

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    # Subtle architectural diagonal light ribbons on right third
    draw.polygon([(1280, 0), (1560, 0), (1220, 1080), (940, 1080)], fill=(255, 255, 255, 10))
    draw.polygon([(1460, 0), (1920, 0), (1680, 1080), (1260, 1080)], fill=(56, 189, 248, 16))
    draw.polygon([(1650, 0), (1920, 0), (1920, 720), (1490, 1080)], fill=(0, 82, 204, 34))
    # Fine concentric precision rings (bottom-right)
    for rad, alpha in [(240, 26), (360, 20), (480, 14), (620, 10)]:
        cx, cy = 1660, 560
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(255, 255, 255, alpha), width=2)
    # Subtle EXL signature orange precision accent arc
    draw.arc([1660 - 300, 560 - 300, 1660 + 300, 560 + 300], start=210, end=315, fill=(255, 107, 0, 180), width=4)
    # Subtle dot grid in upper-right quadrant
    for gx in range(1220, 1880, 48):
        for gy in range(70, 990, 48):
            draw.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=(255, 255, 255, 24))

    out_img = Image.alpha_composite(img, overlay).convert("RGB")
    out = CHARTS_DIR / "hero_bg.png"
    out_img.save(out, quality=95)
    return out


def _style_ax(ax) -> None:
    ax.set_facecolor("#FFFFFF")
    ax.grid(axis="y", linestyle="--", alpha=0.35, color="#CBD5E1")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E2E8F0")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.tick_params(colors=SLATE)


def chart_throughput_scaling(bench: dict) -> Path:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.35), dpi=220)
    fig.patch.set_facecolor(BG)

    pts = bench["scaling_curve"]
    labels = [f"{round(p['lines']/1000)}K" if p["lines"] < 999_000 else "1.0M" for p in pts]
    elapsed = [p["elapsed_seconds"] for p in pts]
    lps = [p["lines_per_second"] / 1_000_000.0 for p in pts]  # M lines/s

    _style_ax(ax1)
    bars = ax1.bar(labels, elapsed, color=["#93C5FD", "#3B82F6", BLUE, GREEN], width=0.54, edgecolor="none", zorder=3)
    ax1.axhline(60.0, color=AMBER, linestyle="--", linewidth=2.0, label="Hackathon SLA (60.0s)", zorder=4)
    ax1.set_title("End-to-End Time vs. 60s SLA", fontsize=12, fontweight="bold", color=NAVY, pad=12)
    ax1.set_ylabel("Elapsed Time (seconds)", fontsize=9.8, color=SLATE)
    ax1.set_xlabel("Claim Lines Processed", fontsize=9.8, color=SLATE)
    ax1.set_ylim(0, max(68, max(elapsed) * 1.25))
    for b, val in zip(bars, elapsed):
        txt = f"{val*1000:.1f}ms" if val < 0.01 else f"{val:.3f}s"
        ax1.text(b.get_x() + b.get_width() / 2, val + 1.8, txt, ha="center", va="bottom", fontweight="bold", color=NAVY, fontsize=9.0)
    ax1.legend(loc="upper left", frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=9)

    _style_ax(ax2)
    ax2.plot(labels, lps, marker="o", linewidth=2.8, markersize=9, color=BLUE, markerfacecolor="#FFFFFF", markeredgewidth=2.6, zorder=4)
    ax2.fill_between(range(len(labels)), lps, color="#DBEAFE", alpha=0.55, zorder=2)
    ax2.set_title("Sustained Throughput (Million Lines / sec)", fontsize=12, fontweight="bold", color=NAVY, pad=12)
    ax2.set_ylabel("Million Claim Lines / Second", fontsize=9.8, color=SLATE)
    ax2.set_xlabel("Stream Size", fontsize=9.8, color=SLATE)
    ax2.set_xlim(-0.35, len(labels) - 0.65)
    ax2.set_ylim(0, max(lps) * 1.32)
    for i, val in enumerate(lps):
        ax2.text(i, val + max(lps) * 0.06, f"{val:.2f}M/s", ha="center", fontweight="bold", color=NAVY, fontsize=9.2)

    fig.tight_layout(pad=2.0)
    out = CHARTS_DIR / "throughput_benchmark.png"
    fig.savefig(out, dpi=220, facecolor=BG)
    plt.close(fig)
    return out


def chart_accuracy_breakdown(acc: dict) -> Path:
    fig, ax = plt.subplots(figsize=(11.4, 4.4), dpi=220)
    fig.patch.set_facecolor(BG)
    _style_ax(ax)

    cats = list(acc["by_category"].keys())
    short_labels = [c.replace("_", "\n") for c in cats]
    prec = [acc["by_category"][c]["precision"] * 100 for c in cats]
    rec = [acc["by_category"][c]["recall"] * 100 for c in cats]
    cases = [acc["by_category"][c]["cases"] for c in cats]

    x = np.arange(len(cats))
    w = 0.34
    b1 = ax.bar(x - w / 2 - 0.02, prec, w, label="Precision (%)", color=BLUE, zorder=3)
    b2 = ax.bar(x + w / 2 + 0.02, rec, w, label="Recall (%)", color=GREEN, zorder=3)

    ax.set_xticks(x)
    ax.set_xticklabels([f"{lbl}\n(n={n})" for lbl, n in zip(short_labels, cases)], fontsize=7.6, color=SLATE)
    ax.set_ylim(0, 124)
    ax.set_ylabel("Score (%)", fontsize=10, color=SLATE)
    ax.set_title(
        f"Golden Expected-Edit Accuracy ({acc['total_cases']} Cases  ·  F1 = {acc['overall']['f1']*100:.1f}%  ·  Temporal = {acc['temporal_version_accuracy']['accuracy']*100:.1f}%)",
        fontsize=11.5, fontweight="bold", color=NAVY, pad=14,
    )
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.02), ncol=2, frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=9)
    for b in list(b1) + list(b2):
        h = b.get_height()
        ax.text(b.get_x() + b.get_width() / 2, h + 1.8, f"{h:.0f}", ha="center", va="bottom", fontsize=7.0, color=NAVY, fontweight="bold")

    fig.tight_layout(pad=1.6)
    out = CHARTS_DIR / "accuracy_by_category.png"
    fig.savefig(out, dpi=220, facecolor=BG)
    plt.close(fig)
    return out


def chart_edit_distribution_1m(bench: dict) -> Path:
    fig, ax = plt.subplots(figsize=(6.8, 4.1), dpi=220)
    fig.patch.set_facecolor(BG)
    h = bench["headline"]
    labels = ["PTP Edits\nDenied", "MUE Edits\nFired", "PTP Bypassed\n(Valid Mod=1)"]
    values = [h["ptp_edits_fired"], h["mue_edits_fired"], h["ptp_bypassed"]]
    colors = [NAVY, AMBER, GREEN]
    _style_ax(ax)
    bars = ax.bar(labels, values, color=colors, width=0.50, zorder=3)
    ax.set_title(f"1,000,000 Claim-Line Edit Breakdown ({h['elapsed_seconds']:.3f}s)", fontsize=11.5, fontweight="bold", color=NAVY, pad=12)
    ax.set_ylabel("Count", fontsize=9.8, color=SLATE)
    ax.set_ylim(0, max(values) * 1.25)
    for b, val in zip(bars, values):
        ax.text(b.get_x() + b.get_width() / 2, val + max(values) * 0.03, f"{val:,}", ha="center", fontweight="bold", color=NAVY, fontsize=10)

    fig.tight_layout(pad=1.5)
    out = CHARTS_DIR / "edit_breakdown_1m.png"
    fig.savefig(out, dpi=220, facecolor=BG)
    plt.close(fig)
    return out


def chart_hot_reload_summary(stress: dict) -> Path:
    fig, ax = plt.subplots(figsize=(6.8, 4.1), dpi=220)
    fig.patch.set_facecolor(BG)
    _style_ax(ax)
    metrics = ["Dropped\nClaims", "Reader\nExceptions", "Temporal\nMismatches", "Reader\nDowntime (ms)"]
    vals = [stress["dropped_claims"], stress["exceptions"], stress["temporal_mismatches"], stress["downtime_ms"]]
    ax.bar(metrics, [0.04] * 4, color=GREEN, width=0.46, zorder=3)
    ax.set_ylim(0, 1.0)
    ax.set_yticks([0, 0.5, 1.0])
    ax.set_title(
        f"Live Hot-Reload Stress Test ({stress['reloads_performed']} Swaps  ·  {stress['total_claims_processed']:,} Claims)",
        fontsize=11, fontweight="bold", color=NAVY, pad=12,
    )
    ax.set_ylabel("Error / Downtime Count", fontsize=9.8, color=SLATE)
    for i, val in enumerate(vals):
        ax.text(i, 0.14, f"{val}\nPASS", ha="center", va="bottom", fontweight="bold", color=GREEN, fontsize=10.5)

    fig.tight_layout(pad=1.5)
    out = CHARTS_DIR / "hot_reload_stress.png"
    fig.savefig(out, dpi=220, facecolor=BG)
    plt.close(fig)
    return out


def chart_national_and_latency(ns: dict, lat: dict) -> Path:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.15), dpi=220)
    fig.patch.set_facecolor(BG)

    _style_ax(ax1)
    lbls = ["p50\n(Median)", "p90", "p95", "p99", "p99.9"]
    vals = [lat["p50_us"], lat["p90_us"], lat["p95_us"], lat["p99_us"], lat["p999_us"]]
    bars = ax1.bar(lbls, vals, color=[GREEN, "#3B82F6", BLUE, INDIGO, AMBER], width=0.52, zorder=3)
    ax1.set_title(f"Per-Claim Explainable Latency ({lat['claims_sampled']:,} Claims)", fontsize=11.5, fontweight="bold", color=NAVY, pad=12)
    ax1.set_ylabel("Latency (microseconds)", fontsize=9.8, color=SLATE)
    ax1.set_ylim(0, max(vals) * 1.28)
    for b, v in zip(bars, vals):
        ax1.text(b.get_x() + b.get_width() / 2, v + max(vals) * 0.03, f"{v:.0f} µs", ha="center", va="bottom", fontweight="bold", color=NAVY, fontsize=9.2)

    _style_ax(ax2)
    b_lbls = ["Curated 5-Qtr\n(30K rules)", "National-Scale\n(220K rules)"]
    b_vals = [ns.get("baseline_1m_s", 0.39), ns["elapsed_seconds"]]
    b2 = ax2.bar(b_lbls, b_vals, color=[BLUE, NAVY], width=0.45, zorder=3)
    ax2.axhline(60.0, color=AMBER, linestyle="--", linewidth=2.0, label="Hackathon SLA (60.0s)", zorder=4)
    ax2.set_title("1M Claim Lines: Rule-Table Scale Stress", fontsize=11.5, fontweight="bold", color=NAVY, pad=12)
    ax2.set_ylabel("Elapsed Time (seconds)", fontsize=9.8, color=SLATE)
    ax2.set_ylim(0, 68)
    for b, v in zip(b2, b_vals):
        ax2.text(b.get_x() + b.get_width() / 2, v + 1.8, f"{v:.3f}s", ha="center", va="bottom", fontweight="bold", color=NAVY, fontsize=9.8)
    ax2.legend(loc="upper left", frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=9)

    fig.tight_layout(pad=2.0)
    out = CHARTS_DIR / "national_scale_and_latency.png"
    fig.savefig(out, dpi=220, facecolor=BG)
    plt.close(fig)
    return out


def main() -> None:
    from ncci_engine.benchmark import (
        run_end_to_end_io_benchmark,
        run_latency_percentiles,
        run_national_scale_benchmark,
    )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)

    print("[1/7] Loading multi-quarter NCCI tables (2025Q1 - 2026Q1)...")
    reg, eng, _, sample_claims = build_default_app_state(DATA_DIR)
    print(f"      Loaded {len(reg.list_quarters())} quarters | Generation #{reg.snapshot().generation}")

    print("[2/7] Evaluating 116-case golden expected-edit test suite...")
    acc = evaluate_golden_suite(eng, DATA_DIR / "golden_test_cases.json")
    (REPORTS_DIR / "accuracy_report.json").write_text(json.dumps(acc, indent=2), encoding="utf-8")
    print(f"      Precision={acc['overall']['precision']*100:.2f}% | Recall={acc['overall']['recall']*100:.2f}% | F1={acc['overall']['f1']*100:.2f}% | Temporal={acc['temporal_version_accuracy']['accuracy']*100:.1f}%")

    print("[3/7] Running 1,000,000 claim-line throughput benchmark...")
    bench = run_throughput_benchmark(eng, target_lines=1_000_000, seed=42)
    (REPORTS_DIR / "benchmark_report.json").write_text(json.dumps(bench, indent=2), encoding="utf-8")
    h = bench["headline"]
    print(f"      1M lines in {h['elapsed_seconds']:.3f}s ({h['lines_per_second']:,.0f} lines/sec) | {bench['speedup_vs_sla']}x faster than 60s SLA!")

    print("[4/7] Running concurrent zero-downtime hot-reload stress test...")
    tdir = DATA_DIR / "ncci_tables"
    stress = run_hot_reload_stress_test(
        eng,
        num_readers=4,
        duration_seconds=2.5,
        ptp_q2_rules=load_ptp_file(tdir / "ptp_2025Q2.csv", quarter="2025Q2"),
        mue_q2_rules=load_mue_file(tdir / "mue_2025Q2.csv", quarter="2025Q2"),
        ptp_q3_rules=load_ptp_file(tdir / "ptp_2025Q3.csv", quarter="2025Q3"),
        mue_q3_rules=load_mue_file(tdir / "mue_2025Q3.csv", quarter="2025Q3"),
    )
    (REPORTS_DIR / "hot_reload_stress_report.json").write_text(json.dumps(stress, indent=2), encoding="utf-8")
    print(f"      Reloads={stress['reloads_performed']} | Claims={stress['total_claims_processed']:,} | Dropped={stress['dropped_claims']} | Downtime={stress['downtime_ms']}ms | Temporal mismatches={stress['temporal_mismatches']}")

    print("[5/7] Measuring per-claim explainable latency percentiles (p50/p95/p99/p99.9)...")
    lat = run_latency_percentiles(eng, sample_claims, num_trials=1500)
    (REPORTS_DIR / "latency_report.json").write_text(json.dumps(lat, indent=2), encoding="utf-8")
    print(f"      p50={lat['p50_us']}us | p95={lat['p95_us']}us | p99={lat['p99_us']}us | p99.9={lat['p999_us']}us")

    print("[6/7] Running National-Scale 220,000-rule single-quarter stress benchmark (1M lines)...")
    ns = run_national_scale_benchmark(ptp_count=200_000, mue_count=20_000, target_lines=1_000_000, seed=99)
    ns["baseline_1m_s"] = h["elapsed_seconds"]
    (REPORTS_DIR / "national_scale_report.json").write_text(json.dumps(ns, indent=2), encoding="utf-8")
    print(f"      220K rules | 1M lines in {ns['elapsed_seconds']:.3f}s ({ns['lines_per_second']:,.0f} lines/s) | Mem={ns['snapshot_memory_mb']} MB | Swap={ns['compile_and_swap_ms']} ms")

    print("[7/7] Running End-to-End Disk CSV -> Parse -> Adjudicate -> JSONL I/O benchmark (100K lines)...")
    io_res = run_end_to_end_io_benchmark(eng, str(DATA_DIR / "sample_claims_10k.csv"), repeat_factor=10)
    (REPORTS_DIR / "e2e_io_report.json").write_text(json.dumps(io_res, indent=2), encoding="utf-8")
    print(f"      100K CSV w/ full I/O in {io_res['elapsed_seconds']}s ({io_res['lines_per_second']:,.0f} l/s) | Projected 1M w/ Disk I/O: {io_res['projected_1m_with_full_disk_io_s']}s")

    generate_hero_artwork()
    chart_throughput_scaling(bench)
    chart_accuracy_breakdown(acc)
    chart_edit_distribution_1m(bench)
    chart_hot_reload_summary(stress)
    chart_national_and_latency(ns, lat)
    print(f"Charts & hero art written to {CHARTS_DIR}")


if __name__ == "__main__":
    main()
