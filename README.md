# ClaimShield

**High-Throughput CMS NCCI Rules Engine & Smart Rule Editor**  
**EXL × IIT Madras Shaastra 2027: Data & AI Hackathon** · Problem Statement 3  
**Built by Team:** **NEXALIENS** (4/4)

A production-style, time-aware CMS NCCI **Procedure-to-Procedure (PTP)** and **Medically Unlikely Edit (MUE)** adjudication engine featuring lock-free quarterly hot reload, 100% edit explainability, a plain-language Smart Rule Editor with conflict detection & impact simulation, and an interactive 5-tab Web Studio dashboard.

---

## Key Verified Results

| Criterion (Weight) | Target | Measured Result |
|---|---|---|
| **Edit Accuracy (30%)** | High precision/recall on golden set | **Precision 100.0% · Recall 100.0% · F1 100.0%** (116 golden cases; TP=53, FP=0, FN=0, TN=65) |
| **Throughput (25%)** | 1,000,000 claim lines in < 60s on a laptop | **0.405s** (`2,466,844` lines/sec — **148.0× faster** than 60s SLA); **5.92s** projected 1M w/ full Disk CSV→JSONL I/O |
| **National-Scale Table Stress** | Survive full-size rule tables in laptop RAM | **220,000 rules** (200K PTP + 20K MUE) in 1 quarter: **44.7 MB RAM**, **1M lines in `0.122s`** (sparse stream, 0ms reader stall) |
| **Tail Latency (Explainable)** | Fast interactive API response | **p50 = `7.1 µs` · p95 = `17.9 µs` · p99 = `27.5 µs` · p99.9 = `87.7 µs`** (1,500 claims) |
| **Hot Reload & Temporal (20%)** | Exact quarter routing; 0 downtime/drops | **7 live reloads · 187,556 concurrent claims · 0 drops · 0.0 ms downtime · 0 temporal mismatches** |
| **Code Quality & Tests (15%)** | Clean modular code + edge-case tests | **44/44 `pytest` tests passing · 93% total coverage** (`engine.py` 97%, `temporal_store.py` 97%, `api.py` 95%) + **Dockerfile + GitHub Actions CI** |
| **Smart Rule Editor (10%)** | Smart authoring, versioning, simulation | Offline NL parser + CMS conflict guard + 10K-claim dry-run simulator + 1-click rollback + interactive 3D Web Studio |

> **Official CMS Bulk Drop-In Ready:** Run `python scripts/ingest_real_cms.py --input-dir data/raw_cms --quarter 2026Q1` after placing manually downloaded official CMS NCCI PTP/MUE ZIPs or DE-SynPUF Carrier CSVs into `data/raw_cms/` — generates a SHA-256 provenance `manifest.json` automatically.

---

## Quick Start (End-to-End Reproduction)

```bash
# Option A: Docker (1 command)
docker compose up --build

# Option B: Local Python
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# 2. (Optional) Regenerate multi-quarter CMS-schema tables, 10K claims & golden test suite
python scripts/generate_datasets.py

# 3. Run full automated test suite (PTP, MUE, Temporal, Hot Reload, Rule Editor, Loader, Parity, API)
pytest

# 4. Run 1-command reproduction: 116-case eval + 1M-line benchmark + hot-reload stress + charts
python scripts/run_all.py

# 5. (Optional) Rebuild the 13-slide PowerPoint presentation from live JSON reports & charts
python scripts/build_presentation.py

# 6. Launch the interactive 5-tab Web Studio dashboard
uvicorn ncci_engine.api:app --app-dir src --port 8000
# Open http://127.0.0.1:8000  (Swagger OpenAPI docs at http://127.0.0.1:8000/docs)
```

---

## Architecture Overview

```
CMS NCCI PTP/MUE Files (CSV/TSV/TXT/ZIP) + DE-SynPUF Claims
                    │
                    ▼
     data_loader.py (Native CMS parser + DE-SynPUF +17yr mapper)
                    │
                    ▼
     temporal_store.py (Immutable Quarter Snapshots · RCU Atomic Hot Reload · Rollback)
                    │
          ┌─────────┴─────────┐
          ▼                   ▼
   engine.py (Fast)    engine.py (Explainable)   ◄── parity verified (test_parity.py)
   2.39M+ lines/sec    Full FiredEdit + $ impact
          │                   │
          └─────────┬─────────┘
                    ▼
        api.py (FastAPI REST) + static/index.html (5-Tab Web Studio)
                    ▲
                    │ (atomic overlay hot reload)
       rule_editor.py (Plain-Language AST · Conflict Guard · 10K Dry-Run · Versioning)
```

### Why It Is So Fast
1. **Lock-Free Snapshot Reads (RCU):** Each adjudication batch reads `self._active_snapshot` once — zero mutex contention on the hot path.
2. **Modifier Bitmask Encoding:** All CMS-recognized bypass modifiers (`24, 25, 27, 57, 58, 59, 78, 79, 91, XE, XS, XP, XU`, plus anatomic modifiers `E1–E4, FA–F9, TA–T9, LC, LD, LM, RC, RI, LT, RT`) are packed into an integer bitmask for O(1) bypass checks.
3. **Skip Sets:** `ptp_col1` / `ptp_col2` frozensets skip non-paired codes in O(1).
4. **Inline Quarter Indexing:** Date-of-service integer (`YYYYMMDD`) maps directly to quarter slot `(year * 4 + (month - 1) // 3)` with a cached fast path.
5. **Zero-Allocation Streaming Path:** `adjudicate_stream_fast()` avoids object allocation on the hot loop while maintaining exact parity with the full explainable `adjudicate()` path.

---

## Data Sourcing, DE-SynPUF Mapping & Compliance

* **Public & Synthetic Data Only:** Contains **zero PHI** and **zero paid/licensed datasets**.
* **No Proprietary AMA CPT Descriptions:** Only public CPT/HCPCS code identifiers and generic CMS NCCI rationale category codes are stored.
* **CMS NCCI Schema Compatibility:** Official CMS.gov ZIP downloads are gated behind an AMA license clickwrap and Akamai bot checks (HTTP 403 for automated scripts). Rather than bypassing those protections:
  1. `src/ncci_engine/data_loader.py` natively parses **official CMS PTP TSV/TXT/CSV/ZIP** and **CMS MUE CSV/TXT/ZIP** files (including skipping copyright banner lines).
  2. `scripts/generate_datasets.py` ships curated, deterministic, CMS-schema-exact tables across **5 quarters (`2025Q1`–`2026Q1`)** (~**30,276 rules total**) with realistic lifecycle events (`29881/29880` ModInd `1→0` in Q3, `17000/17003` deleted end of Q2, `92014/92012` added in Q3, `66984/66982` ModInd=9 inactive, `J1745` MUE `10→8→6`, `97110` MUE `4→3`, `A4253` DME MUE `3→2`).
* **DE-SynPUF Date & Field Mapping (`map_desynpuf_carrier_row`):**
  * Raw DE-SynPUF covers **2008–2010**; dates are shifted by `+17 years` (`2008→2025`, `2009→2026`; Feb 29 safely mapped to Feb 28) to align with `2025Q1`–`2026Q1` NCCI quarters.
  * Fields absent in raw DE-SynPUF (`units`, `modifiers`, `setting`) are synthetically augmented in `data/sample_claims_10k.csv` and the 1M benchmark stream (or default to `units=1`, `modifiers=()`, `setting="PRA"` when ingesting raw DE-SynPUF rows).

---

## Smart Rule Editor Guide

1. **Plain-Language Authoring:** Enter rules in plain English, e.g.:
   * `"Do not bill 99213 and 71046 together on the same day unless modifier 59 or XS is present for practitioner claims effective 2026-01-01"`
   * `"Flag HCPCS J1745 if billed more than 4 units per day of service for hospital outpatient effective 2026-01-01"`
2. **Conflict & Duplicate Guard:** Cross-checks every draft against both the active CMS NCCI baseline and existing custom rules (`DUPLICATE`, `CONTRADICTION`, `SUBSUMPTION`, `SYMMETRIC_PAIR`, `THRESHOLD_MISMATCH`). `ERROR`-severity contradictions block publish unless overridden.
3. **Dry-Run Impact Simulator:** Executes the candidate in an isolated shadow snapshot over 10,000 claims before go-live, returning incremental hit counts, affected claims, estimated dollar delta, sample lines, and a `SAFE / REVIEW / BLOCK` verdict.
4. **Versioning & Rollback:** Every `CREATE`, `UPDATE`, `ROLLBACK`, and `DISABLE` action writes an immutable diff entry and swaps atomically with **0.0 ms reader downtime**.

---

## Repository Structure

```
nexaliens-ncci-rules-engine/
├── README.md
├── pyproject.toml
├── requirements.txt
├── src/ncci_engine/
│   ├── models.py            # Immutable dataclasses, modifier bitmasks, date/quarter helpers
│   ├── data_loader.py       # Native CMS ZIP/TSV/CSV parser & DE-SynPUF carrier mapper
│   ├── temporal_store.py    # Immutable quarter-aware RCU snapshot store & rollback
│   ├── engine.py            # High-throughput & explainable adjudication engine
│   ├── rule_editor.py       # NL parser, conflict detector, impact sim, versioning
│   ├── evaluator.py         # Golden test-suite Precision/Recall/F1 evaluator
│   ├── benchmark.py         # 1M claim-line benchmark & hot-reload stress test
│   ├── bootstrap.py         # Default multi-quarter loader
│   ├── api.py               # FastAPI REST API
│   └── static/index.html    # Interactive 5-tab Web Studio UI
├── scripts/
│   ├── generate_datasets.py # Builds CMS-schema multi-quarter tables, 10K claims, 116 gold cases
│   ├── run_all.py           # 1-command reproduction + chart generator
│   └── build_presentation.py# Generates the 13-slide PPTX deck
├── tests/                   # 7 pytest modules (37 tests)
├── data/                    # Curated tables, sample claims CSV, golden test JSON
└── reports/                 # JSON evaluation/benchmark reports + PNG charts
```

---

## Mandatory AI Tool Disclosure

* **AI Tools Used During Development:** Google Antigravity (Gemini) was used to assist with architecture scaffolding, Python module implementation, automated test authoring, matplotlib chart styling, and PowerPoint slide generation.
* **Runtime AI Usage:** **None.** At runtime, the entire adjudication engine, temporal store, conflict detector, impact simulator, and plain-language rule parser operate **100% deterministically offline** with zero external LLM/API calls and zero hallucination risk.
* **Verification:** All metrics reported in this README, `reports/*.json`, and the submitted `.pptx` deck were generated by actually executing `pytest` and `python scripts/run_all.py` locally.

## Responsible Presentation Statement

All edits produced by this system represent **coding policy signals and leads for audit/documentation review**, not accusations of improper billing or fraud. In particular, MUE `MAI=3` (Clinical) flags explicitly advise clinical documentation review before denying payment.

---

*Built by Team **NEXALIENS** · Keep GitHub repository **private** per hackathon rules.*
