"""
Cache-aware service layer for IDC Pulse.

Single source of truth for how each result is computed AND keyed in the cache, so the web
app (app.py) and the warm-up job (precompute.py) read/write the SAME entries. Every result
is served through fcache, which is keyed on the source datamart's version — so BigQuery and
the LLM are only hit when the source actually changes.
"""
from __future__ import annotations

import bq_engine
import narrative
import fcache


def fsig(filters: dict | None) -> str:
    """Canonical, stable signature for a filter dict (order-independent)."""
    return repr(tuple(sorted((k, tuple(v) if isinstance(v, list) else v)
                             for k, v in (filters or {}).items())))


def get_periods(grain: str, email: str | None):
    return fcache.get_or_compute(
        "periods", f"{grain}|{email or ''}",
        lambda: bq_engine.periods(grain, email))[0]


def get_filter_options():
    return fcache.get_or_compute("filteropts", "all", bq_engine.filter_options)[0]


def get_payload(grain: str, period, filters: dict | None, email: str | None):
    key = f"{grain}|{period}|{fsig(filters)}|{email or ''}"
    return fcache.get_or_compute("payload", key, lambda: bq_engine.build_payload(
        grain=grain, period=period, email=email, filters=filters))[0]


def get_insight(grain: str, payload: dict, filters: dict | None, email: str | None):
    key = f"{grain}|{payload['current']}|{fsig(filters)}|{email or ''}"
    return fcache.get_or_compute("insight", key, lambda: narrative.build_insights(
        payload, email=email))[0]


def get_statement(grain: str, period, n_cols: int, filters: dict | None, email: str | None):
    key = f"{grain}|{period}|{n_cols}|{fsig(filters)}|{email or ''}"
    return fcache.get_or_compute("statement", key, lambda: bq_engine.statement(
        grain=grain, period=period, n_cols=n_cols, email=email, filters=filters))[0]


def get_movers(dim: str, group: str, grain: str, period, filters: dict | None,
               email: str | None):
    key = f"{dim}|{group}|{grain}|{period}|{fsig(filters)}|{email or ''}"
    return fcache.get_or_compute("movers", key, lambda: bq_engine.movers(
        dim=dim, group=group, grain=grain, period=period, email=email, filters=filters))[0]


def get_drill(level1: str, grain: str, period, filters: dict | None, email: str | None):
    key = f"{level1}|{grain}|{period}|{fsig(filters)}|{email or ''}"
    return fcache.get_or_compute("drill", key, lambda: bq_engine.category_drill(
        level1, grain=grain, period=period, email=email, filters=filters))[0]
