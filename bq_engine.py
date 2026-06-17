"""
IDC Pulse — BigQuery engine (scaffold).

Mirrors the URVE Pulse pattern: a thin, entitlement-aware, aggregate-only query layer
over the Indirect-Cost datamart. The dataset/tables and the IDC metric definition are
config-driven and still TBD — fill them in once the data source + metric are confirmed.

Metric definition (TODO — confirm with the business):
  IDC = <indirect cost numerator> / <denominator>   (or a $ amount)
"""
from __future__ import annotations

import functools
import os
from google.cloud import bigquery

# --- Config (set via env once the real source is known) -------------------------------
# Project that owns the IDC tables, and the dataset. Billing/compute project may differ
# (set IDC_BQ_BILLING_PROJECT in Cloud Run where the runtime SA has jobUser there).
PROJECT = os.environ.get("IDC_BQ_PROJECT", "")            # TODO: e.g. "tw-..."
DATASET = os.environ.get("IDC_DATASET", "")               # TODO: e.g. "<project>.<dataset>"
BILLING_PROJECT = os.environ.get("IDC_BQ_BILLING_PROJECT") or PROJECT or None


@functools.lru_cache(maxsize=1)
def _client() -> bigquery.Client:
    return bigquery.Client(project=BILLING_PROJECT) if BILLING_PROJECT else bigquery.Client()


def _rows(sql: str, params: list | None = None) -> list[dict]:
    job_cfg = bigquery.QueryJobConfig(query_parameters=params or [])
    return [dict(r) for r in _client().query(sql, job_config=job_cfg).result()]


def configured() -> bool:
    """True once the IDC dataset has been wired up."""
    return bool(PROJECT and DATASET)


def build_payload(grain: str = "monthly", period: str | None = None,
                  email: str | None = None, filters: dict | None = None) -> dict:
    """Return the IDC dashboard payload. STUB until the dataset + metric are confirmed —
    raises so app.py falls back to the placeholder/mock surface."""
    if not configured():
        raise RuntimeError("IDC dataset not configured yet (set IDC_BQ_PROJECT / IDC_DATASET).")
    # TODO: implement the real aggregation once the source table + IDC metric are known.
    raise NotImplementedError("IDC build_payload not implemented yet.")


if __name__ == "__main__":
    print("IDC bq_engine — configured:", configured(), "| project:", PROJECT or "(unset)")
