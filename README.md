# IDC Pulse

Standalone **Indirect Cost** intelligence product — a sibling to URVE Pulse, built on the
same stack (Flask · BigQuery · Vertex/Gemini · Cloud Run) but with its **own data source
and its own layout** (from the provided design).

## Status: scaffold
Runnable skeleton that boots and serves a placeholder. To bring it to life we need:
1. **Design** — the `.dash` / slides (screens, tiles, charts, flow).
2. **BigQuery source** — `project.dataset.table` + key columns. Set:
   - `IDC_BQ_PROJECT` — project that owns the tables
   - `IDC_DATASET` — `<project>.<dataset>`
   - `IDC_BQ_BILLING_PROJECT` — (optional) compute/billing project
3. **IDC metric** — numerator ÷ denominator (or a $ amount), the period grain, and whether
   up or down is "good".

## Run locally
```bash
cd ~/IDC_Analysis
uv venv && uv pip install -r requirements.txt      # first time
.venv/bin/python app.py                            # serves http://127.0.0.1:5002
```
Uses your gcloud Application Default Credentials for BigQuery (same as URVE Pulse).

## Files
- `app.py` — Flask app (port 5002), `/`, `/healthz`, `/api/summary` (placeholder until wired).
- `bq_engine.py` — entitlement-aware, aggregate-only BigQuery layer (config-driven; metric TBD).
- `templates/index.html` — placeholder shell (brand palette); real screens come from the design.
