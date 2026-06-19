"""
Freshness-keyed persistent cache for IDC Pulse.

The source datamart refreshes only ~once a month, so recomputing on every request is
wasteful. We key every cached result on the fact table's last-modified timestamp — a
cheap BigQuery *metadata* call (no scan, no cost) — so BigQuery and the LLM are hit only
when the source actually changes. Otherwise results are served from local disk and
survive process restarts. "BigQuery generates, the cache serves."

The version probe is itself memoised in-process for IDC_CACHE_TTL seconds so we don't make
a metadata round-trip on every request.

Env:
  IDC_CACHE_DIR   override the cache directory (default: <app>/.idc_cache)
  IDC_CACHE_TTL   seconds between source-freshness probes (default: 300)
  IDC_CACHE_OFF=1 disable the cache entirely (always recompute)
"""
from __future__ import annotations

import hashlib
import json
import os
import time

CACHE_DIR = os.environ.get("IDC_CACHE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".idc_cache")
_TTL = int(os.environ.get("IDC_CACHE_TTL", "300"))
_ver = {"token": None, "at": 0.0}
_mem: dict = {}            # in-process L1: (kind, version, key) -> value


def enabled() -> bool:
    return os.environ.get("IDC_CACHE_OFF") != "1"


def data_version() -> str:
    """Token identifying the current source state (fact table last-modified epoch).
    Memoised for _TTL seconds. Falls back to '0' if the probe fails (still caches, but
    a single shared bucket until the next successful probe)."""
    now = time.time()
    if _ver["token"] is not None and now - _ver["at"] < _TTL:
        return _ver["token"]
    tok = "0"
    try:
        import bq_engine
        t = bq_engine._client().get_table(f"{bq_engine.DATASET}.fact_ledger_summary")
        if t.modified:
            tok = str(int(t.modified.timestamp()))
    except Exception:  # noqa: BLE001 — never let a freshness probe break a request
        tok = _ver["token"] or "0"
    _ver.update(token=tok, at=now)
    return tok


def _path(kind: str, version: str, key: str) -> str:
    h = hashlib.sha1(f"{kind}|{version}|{key}".encode()).hexdigest()[:20]
    return os.path.join(CACHE_DIR, f"{kind}__{version}__{h}.json")


def get_or_compute(kind: str, key: str, compute):
    """Return (value, cached: bool). Looks in L1 mem -> disk -> compute()."""
    if not enabled():
        return compute(), False
    version = data_version()
    mk = (kind, version, key)
    if mk in _mem:
        return _mem[mk], True

    os.makedirs(CACHE_DIR, exist_ok=True)
    p = _path(kind, version, key)
    if os.path.exists(p):
        try:
            with open(p) as f:
                val = json.load(f)
            _mem[mk] = val
            return val, True
        except Exception:  # noqa: BLE001 — corrupt file: fall through and recompute
            pass

    val = compute()
    try:
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(val, f, default=str)
        os.replace(tmp, p)            # atomic
        _prune(kind, version)
    except Exception:  # noqa: BLE001
        pass
    _mem[mk] = val
    return val, False


def _prune(kind: str, keep_version: str) -> None:
    """Drop disk files for this kind from older source versions."""
    try:
        for fn in os.listdir(CACHE_DIR):
            if fn.startswith(f"{kind}__") and f"__{keep_version}__" not in fn:
                try:
                    os.remove(os.path.join(CACHE_DIR, fn))
                except OSError:
                    pass
    except OSError:
        pass


def stats() -> dict:
    n = 0
    try:
        n = len([f for f in os.listdir(CACHE_DIR) if f.endswith(".json")])
    except OSError:
        pass
    return {"enabled": enabled(), "version": data_version(),
            "mem_entries": len(_mem), "disk_files": n, "dir": CACHE_DIR}
