"""
Warm the IDC Pulse cache for the common views so the first user request after a datamart
refresh is instant. Run this right after the monthly source refresh (or on deploy):

    .venv/bin/python precompute.py

It computes the unfiltered latest-period payload + AI insight for every grain. Everything
is written through fcache, keyed on the current source version; subsequent app requests
serve from disk. Per-region / per-filter views still compute lazily on first access.
"""
from __future__ import annotations

import os
import time

import bq_engine
import fcache
import service

EMAIL = os.environ.get("IDC_DEMO_EMAIL") or None


def warm() -> None:
    if not bq_engine.configured():
        raise SystemExit("IDC dataset not configured.")
    print("source version:", fcache.data_version())
    service.get_filter_options()
    for grain in bq_engine.GRAINS:
        t0 = time.time()
        pers = service.get_periods(grain, EMAIL)
        period = pers[0]["value"]                                 # latest, the UI default
        # warm both the explicit-period key (what the UI sends) and the None key (safety)
        payload = service.get_payload(grain, period, None, EMAIL)
        service.get_payload(grain, None, None, EMAIL)
        service.get_statement(grain, period, 3, None, EMAIL)
        # "What moved it" defaults (cheap, no LLM): each dimension at the all-groups scope
        for dim in ("level1", "level2", "region", "org_type"):
            service.get_movers(dim, "all", grain, period, None, EMAIL)
        service.get_insight(grain, payload, None, EMAIL)          # the slow LLM step
        print(f"  warmed {grain:<10} {payload['current_label']:<10} in {time.time()-t0:.1f}s")
    print("done:", fcache.stats())


if __name__ == "__main__":
    warm()
