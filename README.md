# IDC Pulse

Standalone **Indirect Cost** intelligence product — a sibling to URVE Pulse, built on the
same stack (Flask · BigQuery · Vertex/Gemini · Cloud Run).

## What it does
An **IDC % review page** with AI insights. For a chosen month it shows the IDC % move
(month-over-month), breaks it down by region, decomposes the drivers by
`idc_category_level2`, and asks Gemini to explain **what changed, where it shifted,
which category drove it, and how to fix it**.

**IDC % = IDC Cost / Revenue** (value field `usd_amount` on `fact_ledger_summary`):
- **IDC Cost** = `regional_pnl_category` ∈ {Controllable IDC, IT / Seat cost allocation,
  Standard cost Allocation Variance, Vacation expense, Pursuit and Market Development Cost}
- **Revenue** = `regional_pnl_category` ∈ {Client Expense Reimbursement, Other Revenue,
  PS Revenue} — stored negative in the ledger, so negated.
- IDC % is an overhead ratio: **lower is better**; a rise is adverse.

## Run locally
```bash
cd ~/IDC_Analysis
uv venv && uv pip install -r requirements.txt      # first time
.venv/bin/python app.py                            # serves http://127.0.0.1:5002
```
Uses your gcloud Application Default Credentials for BigQuery + Vertex (same as URVE Pulse).

## Data source
BigQuery `tw-forecasting-d487.idc_cost_mart`. Period key:
`standard_dim_calendar.month_start_date` (INTEGER `YYYYMM01`). Config via env:
- `IDC_BQ_PROJECT` (default `tw-forecasting-d487`) / `IDC_DATASET`
- `IDC_BQ_BILLING_PROJECT` (default `tw-dp-operational-excellence`) — where jobs run
- `IDC_GCP_PROJECT` / `IDC_VERTEX_LOCATION` / `IDC_MODEL` — Vertex Gemini
- `IDC_DEMO_EMAIL` — optional entitlement scope (None = unrestricted)

## Performance — freshness-keyed cache
The source datamart refreshes only ~once a month, so results are cached and BigQuery + the
LLM are hit **only when the source actually changes**. Every result is keyed on the fact
table's last-modified timestamp (a cheap metadata probe, no scan), served from local disk,
and survives restarts. Cold compute ≈ 12s (summary) / ~40s (AI insight); warm ≈ 1ms.

- `fcache.py` — the freshness-keyed disk cache (`IDC_CACHE_DIR`, `IDC_CACHE_TTL`, `IDC_CACHE_OFF`).
- `service.py` — cache-aware service layer; single source of truth for cache keys so the app
  and the warm-up job share entries.
- `precompute.py` — run **after each monthly refresh** to warm the common views
  (`.venv/bin/python precompute.py`); eliminates first-hit latency.
- `GET /api/cache` — cache + source-version visibility.

## Files
- `app.py` — Flask app (port 5002): `/`, `/healthz`, `/api/cache`, `/api/periods`,
  `/api/summary`, `/api/insights`, `/api/drill`.
- `bq_engine.py` — entitlement-aware, aggregate-only BigQuery layer; `build_payload()` returns
  overall + by-region IDC % and `idc_category_level2` movement. Dedupes fan-out dims.
- `narrative.py` — assembles the numbers + an IDC analyst playbook → Gemini → structured insights.
- `llm.py` — Vertex Gemini adapter (`generate_json` with schema).
- `templates/index.html` — the review page: slicers, KPI tiles, region + category tables, AI insight card.
