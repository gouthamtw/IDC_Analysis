"""
IDC Pulse — BigQuery engine.

Entitlement-aware, aggregate-only query layer over the Indirect-Cost datamart, mirroring
the URVE Pulse pattern.

Metric definition (confirmed with the business):
  IDC %   = IDC Cost / Revenue          (value field = usd_amount on fact_ledger_summary)
  IDC Cost (numerator)   = SUM(usd_amount) where regional_pnl_category IN IDC_COST_CATS
  Revenue  (denominator) = -SUM(usd_amount) where regional_pnl_category IN REVENUE_CATS
                           (revenue is stored NEGATIVE in the ledger, so we negate it)

Period grain is monthly; the period key is standard_dim_calendar.month_start_date
(INTEGER, YYYYMM01 — e.g. April 2026 = 20260401).
"""
from __future__ import annotations

import functools
import os
from google.cloud import bigquery

# --- Config -----------------------------------------------------------------------------
PROJECT = os.environ.get("IDC_BQ_PROJECT", "tw-forecasting-d487")     # datamart project
DATASET = os.environ.get("IDC_DATASET", f"{PROJECT}.idc_cost_mart")
# Jobs run in BILLING_PROJECT; tables are referenced fully-qualified to the datamart.
BILLING_PROJECT = os.environ.get("IDC_BQ_BILLING_PROJECT") or "tw-dp-operational-excellence"

FACT = f"`{DATASET}.fact_ledger_summary`"
CAL = f"`{DATASET}.standard_dim_calendar`"
# Region comes from the generating-org dim (keyed by generating_office_id = location_id);
# org_type from the delivery-org dim. (The datamart's monthly refresh consolidated the
# former dim_geography_details / delivery_org_bridge into these standard_dim_* tables.)
GEO = f"`{DATASET}.standard_dim_generating_org`"
ORG = f"`{DATASET}.standard_dim_delivery_org`"
SALES = f"`{DATASET}.standard_dim_sales_org`"
UENT = f"`{DATASET}.user_entitlements`"

# --- Metric buckets (EXACT regional_pnl_category strings, verified against the table) ----
IDC_COST_CATS = [
    "Controllable IDC",
    "IT / Seat cost allocation",
    "Standard cost Allocation Variance",
    "Vacation expense",
    "Pursuit and Market Development Cost",
]
REVENUE_CATS = [
    "Client Expense Reimbursement",
    "Other Revenue",
    "PS Revenue",
]

# P&L category groups for the "Global - Month" view (mirrors the IDC Review deck, slide 3).
# Each group is a set of regional_pnl_category lines, shown as % of revenue with a MoM trend.
CATEGORY_GROUPS = {
    "Controllable IDC": ["Controllable IDC"],
    "Non-Controllable": ["IT / Seat cost allocation", "Standard cost Allocation Variance",
                         "Vacation expense"],
    "Pursuit & Market Development": ["Pursuit and Market Development Cost"],
}

# "What moved it" controls --------------------------------------------------------------
# Category-group scope slicer: which regional_pnl_category lines feed the movers.
GROUP_SCOPES = {
    "all": IDC_COST_CATS,
    "controllable": CATEGORY_GROUPS["Controllable IDC"],
    "noncontrollable": CATEGORY_GROUPS["Non-Controllable"],
    "pursuits": CATEGORY_GROUPS["Pursuit & Market Development"],
}
# Dimension to group movers by: (sql_expr, need_geo_join, need_org_join).
MOVER_DIMS = {
    "level1":   ("IFNULL(f.idc_category_level1,'(none)')", False, False),
    "level2":   ("IFNULL(f.idc_category_level2,'(none)')", False, False),
    "region":   ("IFNULL(NULLIF(TRIM(geo.region),''),'(unmapped)')", True, False),
    "org_type": ("IFNULL(org.org_type,'(none)')", False, True),
}


@functools.lru_cache(maxsize=1)
def _client() -> bigquery.Client:
    return bigquery.Client(project=BILLING_PROJECT)


def _rows(sql: str, params: list | None = None) -> list[dict]:
    cfg = bigquery.QueryJobConfig(query_parameters=params or [])
    return [dict(r) for r in _client().query(sql, job_config=cfg).result()]


def configured() -> bool:
    return bool(PROJECT and DATASET)


# --- SQL fragments ----------------------------------------------------------------------
def _in_list(name: str, values: list[str]) -> tuple[str, list]:
    """Build a parameterized IN (...) clause + its query params."""
    keys = [f"@{name}{i}" for i in range(len(values))]
    params = [bigquery.ScalarQueryParameter(f"{name}{i}", "STRING", v)
              for i, v in enumerate(values)]
    return "(" + ",".join(keys) + ")", params


# {p} is the name of an INT64 ARRAY param holding the month_start_dates of the period
# (one month for monthly, three for quarterly, up to twelve for yearly).
_COST_SUM = ("SUM(IF(f.regional_pnl_category IN {cost}, "
             "IF(cal.month_start_date IN UNNEST(@{p}), f.usd_amount, 0), 0))")
_REV_SUM = ("-SUM(IF(f.regional_pnl_category IN {rev}, "
            "IF(cal.month_start_date IN UNNEST(@{p}), f.usd_amount, 0), 0))")


_FILTER_COL = {"region": "geo.region", "org_type": "org.org_type", "market": "so.market",
               "idc_category_level2": "f.idc_category_level2",
               "idc_category_level1": "f.idc_category_level1",
               "department_function": "f.department_function"}


def _joins_for(need_geo: bool, filters: dict, email: str | None,
               need_org: bool = False) -> str:
    """JOIN clauses for the dims actually needed. Dim tables with duplicate keys
    (sales, org) are de-duped to one row/key to avoid fan-out inflation."""
    filters = filters or {}
    joins = [f"JOIN {CAL} cal ON f.calendar_id = cal.calendar_id"]
    if need_geo or "region" in filters:
        joins.append(f"LEFT JOIN {GEO} geo ON f.generating_office_id = geo.location_id")
    if need_org or "org_type" in filters:
        joins.append(f"LEFT JOIN (SELECT delivery_org_id, ANY_VALUE(org_type) org_type "
                     f"FROM {ORG} GROUP BY delivery_org_id) org "
                     f"ON f.delivery_org_id = org.delivery_org_id")
    if "market" in filters:
        joins.append(f"LEFT JOIN (SELECT project_id, ANY_VALUE(market) market "
                     f"FROM {SALES} GROUP BY project_id) so "
                     f"ON f.project_id = so.project_id")
    if email:
        joins.append(f"JOIN {UENT} ue ON ue.entitlement_id = f.entitlement_id "
                     f"AND LOWER(ue.primary_email) = LOWER(@email)")
    return "\n    ".join(joins)


def _where_for(filters: dict, email: str | None) -> tuple[str, list]:
    """WHERE fragment (leading ' AND ') + params for filters + entitlement scope."""
    filters = filters or {}
    wheres, params = [], []
    for i, (dim, val) in enumerate(filters.items()):
        c = _FILTER_COL.get(dim, f"f.{dim}")
        vals = val if isinstance(val, list) else [val]
        clause, ps = _in_list(f"flt{i}", vals)
        wheres.append(f"{c} IN {clause}")
        params += ps
    if email:
        params.append(bigquery.ScalarQueryParameter("email", "STRING", email))
    return (" AND " + " AND ".join(wheres) if wheres else ""), params


# --- Period helpers (grain-aware) -------------------------------------------------------
GRAINS = ("monthly", "quarterly", "yearly")


def _all_months() -> list[int]:
    """All distinct month_start_date present in the fact, ascending (YYYYMM01 ints)."""
    rows = _rows(
        f"SELECT DISTINCT cal.month_start_date m FROM {FACT} f "
        f"JOIN {CAL} cal ON f.calendar_id = cal.calendar_id "
        f"WHERE cal.month_start_date IS NOT NULL ORDER BY m ASC")
    return [int(r["m"]) for r in rows]


def _bucket(month: int, grain: str) -> int:
    """Period key for a month at a grain: monthly=YYYYMM01, quarterly=first month of the
    quarter (YYYYMM01), yearly=YYYY0101."""
    y, m = month // 10000, (month // 100) % 100
    if grain == "yearly":
        return y * 10000 + 101
    if grain == "quarterly":
        qm = ((m - 1) // 3) * 3 + 1
        return y * 10000 + qm * 100 + 1
    return month


def period_label(value: int, grain: str = "monthly") -> str:
    """Grain-aware label: monthly 'Apr 2026', quarterly 'Q2 2026', yearly '2026'."""
    import datetime
    s = str(int(value))
    y, m = int(s[:4]), int(s[4:6])
    if grain == "yearly":
        return str(y)
    if grain == "quarterly":
        return f"Q{(m - 1) // 3 + 1} {y}"
    return datetime.date(y, m, 1).strftime("%b %Y")


def periods(grain: str = "monthly", email: str | None = None) -> list[dict]:
    """Period buckets at the grain, newest first. Each: {value, label, months:[...]}."""
    grain = grain if grain in GRAINS else "monthly"
    buckets: dict[int, list[int]] = {}
    for m in _all_months():
        buckets.setdefault(_bucket(m, grain), []).append(m)
    return [{"value": k, "label": period_label(k, grain), "months": sorted(v)}
            for k, v in sorted(buckets.items(), reverse=True)]


def _resolve(grain: str, period: int | None, email: str | None):
    """-> (curr_value, prev_value, curr_months, prev_months, period_list)."""
    pers = periods(grain, email)
    if not pers:
        raise RuntimeError("No periods found in the IDC datamart.")
    vals = [p["value"] for p in pers]                     # DESC (newest first)
    curr = int(period) if period and int(period) in vals else vals[0]
    i = vals.index(curr)
    prev = vals[i + 1] if i + 1 < len(vals) else None     # next entry is the older period
    curr_months = pers[i]["months"]
    prev_months = pers[i + 1]["months"] if prev is not None else []
    return curr, prev, curr_months, prev_months, pers


def _idc_pct(cost: float, rev: float) -> float | None:
    return round(100 * cost / rev, 2) if rev else None


# --- Main payload -----------------------------------------------------------------------
def build_payload(grain: str = "monthly", period: int | None = None,
                  email: str | None = None, filters: dict | None = None) -> dict:
    """IDC % period-over-period payload: overall + per-region + category movement.
    grain in {monthly, quarterly, yearly}; the prior period is the previous bucket."""
    if not configured():
        raise RuntimeError("IDC dataset not configured (set IDC_BQ_PROJECT / IDC_DATASET).")
    curr, prev, curr_months, prev_months, pers = _resolve(grain, period, email)
    filters = filters or {}
    where_sql, base_params = _where_for(filters, email)
    cost_in, cost_p = _in_list("cost", IDC_COST_CATS)
    rev_in, rev_p = _in_list("rev", REVENUE_CATS)
    all_months = curr_months + prev_months
    pp = base_params + cost_p + rev_p + [
        bigquery.ArrayQueryParameter("curr", "INT64", curr_months),
        bigquery.ArrayQueryParameter("prev", "INT64", prev_months),
        bigquery.ArrayQueryParameter("allm", "INT64", all_months)]

    months = "UNNEST(@allm)"

    def cost(p):  return _COST_SUM.format(cost=cost_in, p=p)
    def rev(p):   return _REV_SUM.format(rev=rev_in, p=p)

    # ----- overall + per-region in one pass -----
    region_sql = f"""
    SELECT IFNULL(NULLIF(TRIM(geo.region),''),'(unmapped)') AS region,
      {cost('curr')} AS cost_c, {rev('curr')} AS rev_c,
      {cost('prev') if prev is not None else '0'} AS cost_p,
      {rev('prev')  if prev is not None else '0'} AS rev_p
    FROM {FACT} f
    {_joins_for(True, filters, email)}
    WHERE cal.month_start_date IN {months} {where_sql}
    GROUP BY region ORDER BY region"""
    region_rows = _rows(region_sql, pp)

    by_region, oc, orv, opc, opr = [], 0.0, 0.0, 0.0, 0.0
    for r in region_rows:
        cc, rc, cp, rp = (float(r["cost_c"]), float(r["rev_c"]),
                          float(r["cost_p"]), float(r["rev_p"]))
        oc += cc; orv += rc; opc += cp; opr += rp
        pc, pp_ = _idc_pct(cc, rc), _idc_pct(cp, rp)
        by_region.append({
            "region": r["region"],
            "idc_cost": round(cc), "revenue": round(rc),
            "idc_pct": pc, "idc_pct_prev": pp_,
            "delta_pp": round(pc - pp_, 2) if (pc is not None and pp_ is not None) else None,
        })

    overall = {
        "idc_cost": round(oc), "revenue": round(orv),
        "idc_cost_prev": round(opc), "revenue_prev": round(opr),
        "idc_pct": _idc_pct(oc, orv), "idc_pct_prev": _idc_pct(opc, opr),
    }
    overall["delta_pp"] = (round(overall["idc_pct"] - overall["idc_pct_prev"], 2)
                           if overall["idc_pct"] is not None
                           and overall["idc_pct_prev"] is not None else None)

    rev_c = overall["revenue"] or 0
    rev_p = overall["revenue_prev"] or 0

    # ----- helper: cost movement by an arbitrary grouping column -----
    def _movement(group_expr: str):
        sql = f"""
        SELECT {group_expr} AS k,
          {cost('curr')} AS cost_c,
          {cost('prev') if prev is not None else '0'} AS cost_p
        FROM {FACT} f
        {_joins_for(False, filters, email)}
        WHERE f.regional_pnl_category IN {cost_in}
          AND cal.month_start_date IN {months} {where_sql}
        GROUP BY k"""
        out = []
        for r in _rows(sql, pp):
            cc, cp = float(r["cost_c"]), float(r["cost_p"])
            delta = cc - cp
            out.append({
                "category": r["k"], "cost": round(cc), "cost_prev": round(cp),
                "delta": round(delta),
                # pp impact on IDC% from this group's cost move (revenue held at current)
                "pp_impact": round(100 * delta / rev_c, 2) if rev_c else None,
            })
        out.sort(key=lambda x: abs(x["delta"]), reverse=True)
        return out

    # idc_category_level2 (existing) + idc_category_level1 (new — same shape)
    cat_l2 = _movement("IFNULL(f.idc_category_level2,'(none)')")
    cat_l1 = _movement("IFNULL(f.idc_category_level1,'(none)')")

    # ----- P&L category groups as % of revenue (the "Global - Month" / slide-3 view) -----
    rpnl = _movement("f.regional_pnl_category")     # one row per regional_pnl_category
    by_rpnl = {r["category"]: r for r in rpnl}
    groups = []
    for gname, cats in CATEGORY_GROUPS.items():
        cc = sum(by_rpnl.get(c, {}).get("cost", 0) for c in cats)
        cp = sum(by_rpnl.get(c, {}).get("cost_prev", 0) for c in cats)
        pc = round(100 * cc / rev_c, 2) if rev_c else None
        pp_ = round(100 * cp / rev_p, 2) if rev_p else None
        groups.append({
            "group": gname, "members": cats,
            "cost": round(cc), "cost_prev": round(cp),
            "pct": pc, "pct_prev": pp_,
            "delta_pp": round(pc - pp_, 2) if (pc is not None and pp_ is not None) else None,
        })

    return {
        "grain": grain,
        "current": curr, "prev": prev,
        "current_label": period_label(curr, grain),
        "prev_label": period_label(prev, grain) if prev is not None else None,
        "periods": [{"value": p["value"], "label": p["label"]} for p in pers],
        "filters": filters or {},
        "overall": overall,
        "by_region": by_region,
        "category_groups": groups,
        "category_movement": cat_l2,        # idc_category_level2 (back-compat key)
        "category_movement_l1": cat_l1,      # idc_category_level1
    }


def category_drill(level1: str, grain: str = "monthly", period: int | None = None,
                   email: str | None = None, filters: dict | None = None) -> dict:
    """idc_category_level2 movement WITHIN a given idc_category_level1 (drill-down).
    Mirrors the category_movement shape so the UI can render it the same way."""
    if not configured():
        raise RuntimeError("IDC dataset not configured.")
    curr, prev, curr_months, prev_months, _ = _resolve(grain, period, email)
    filters = dict(filters or {})
    filters["idc_category_level1"] = level1            # scope to the clicked level-1
    where_sql, base_params = _where_for(filters, email)
    cost_in, cost_p = _in_list("cost", IDC_COST_CATS)
    all_months = curr_months + prev_months
    pp = base_params + cost_p + [
        bigquery.ArrayQueryParameter("curr", "INT64", curr_months),
        bigquery.ArrayQueryParameter("prev", "INT64", prev_months),
        bigquery.ArrayQueryParameter("allm", "INT64", all_months)]

    sql = f"""
    SELECT IFNULL(f.idc_category_level2,'(none)') AS k,
      {_COST_SUM.format(cost=cost_in, p='curr')} AS cost_c,
      {_COST_SUM.format(cost=cost_in, p='prev')} AS cost_p
    FROM {FACT} f
    {_joins_for(False, filters, email)}
    WHERE f.regional_pnl_category IN {cost_in}
      AND cal.month_start_date IN UNNEST(@allm) {where_sql}
    GROUP BY k"""

    # revenue (current) for pp impact — uses the headline revenue (slicer filters only,
    # NOT scoped by the clicked level-1), so a drill row's pp matches the level-1 table.
    rev_filters = {k: v for k, v in filters.items() if k != "idc_category_level1"}
    rev_in, rev_p = _in_list("rev", REVENUE_CATS)
    rwhere, rparams = _where_for(rev_filters, email)
    rpp = rparams + rev_p + [bigquery.ArrayQueryParameter("rcurr", "INT64", curr_months)]
    rev_row = _rows(f"""
    SELECT {_REV_SUM.format(rev=rev_in, p='rcurr')} AS rev_c
    FROM {FACT} f
    {_joins_for(False, rev_filters, email)}
    WHERE cal.month_start_date IN UNNEST(@rcurr) {rwhere}""", rpp)
    rev_c = float(rev_row[0]["rev_c"]) if rev_row else 0

    out = []
    for r in _rows(sql, pp):
        cc, cp = float(r["cost_c"]), float(r["cost_p"])
        delta = cc - cp
        out.append({"category": r["k"], "cost": round(cc), "cost_prev": round(cp),
                    "delta": round(delta),
                    "pp_impact": round(100 * delta / rev_c, 2) if rev_c else None})
    out.sort(key=lambda x: abs(x["delta"]), reverse=True)
    return {"level1": level1, "grain": grain, "current": curr, "prev": prev,
            "current_label": period_label(curr, grain),
            "prev_label": period_label(prev, grain) if prev is not None else None,
            "rows": out}


# IDC % statement (mirrors the deck's hierarchical "IDC %" table) ----------------------
NONCONTROLLABLE_LINES = [
    ("Standard Cost Variance", "Standard cost Allocation Variance"),
    ("Vacation Expenses", "Vacation expense"),
    ("IT & Seats", "IT / Seat cost allocation"),
]
# Non-Beach children within Controllable IDC, by idc_category_level1 (rest -> "Other").
CONTROLLABLE_CHILDREN = ["People & Org", "Revenue Growth", "Operations"]


def statement(grain: str = "monthly", period: int | None = None, n_cols: int = 3,
              email: str | None = None, filters: dict | None = None) -> dict:
    """The hierarchical IDC % statement across the trailing n_cols periods (each a column),
    every line as % of that period's revenue. Mirrors the IDC Review deck table."""
    if not configured():
        raise RuntimeError("IDC dataset not configured.")
    filters = filters or {}
    pers = periods(grain, email)
    if not pers:
        raise RuntimeError("No periods found.")
    vals = [p["value"] for p in pers]
    curr = int(period) if period and int(period) in vals else vals[0]
    i = vals.index(curr)
    cols = list(reversed(pers[i:i + n_cols]))          # oldest -> newest (left to right)
    month_col = {}
    for ci, c in enumerate(cols):
        for m in c["months"]:
            month_col[m] = ci
    all_months = [m for c in cols for m in c["months"]]
    K = len(cols)

    where_sql, base_params = _where_for(filters, email)
    cost_in, cost_p = _in_list("cost", IDC_COST_CATS)
    rev_in, rev_p = _in_list("rev", REVENUE_CATS)
    am = bigquery.ArrayQueryParameter("allm", "INT64", all_months)

    cost_rows = _rows(f"""
    SELECT cal.month_start_date m, f.regional_pnl_category rpnl,
      IFNULL(f.idc_category_level1,'(none)') l1, SUM(f.usd_amount) cost
    FROM {FACT} f {_joins_for(False, filters, email)}
    WHERE f.regional_pnl_category IN {cost_in}
      AND cal.month_start_date IN UNNEST(@allm) {where_sql}
    GROUP BY 1,2,3""", base_params + cost_p + [am])
    rev_rows = _rows(f"""
    SELECT cal.month_start_date m,
      -SUM(IF(f.regional_pnl_category IN {rev_in}, f.usd_amount, 0)) AS rev
    FROM {FACT} f {_joins_for(False, filters, email)}
    WHERE cal.month_start_date IN UNNEST(@allm) {where_sql}
    GROUP BY 1""",
        base_params + rev_p + [bigquery.ArrayQueryParameter("allm", "INT64", all_months)])

    rev = [0.0] * K
    for r in rev_rows:
        ci = month_col.get(int(r["m"]))
        if ci is not None and r["rev"] is not None:
            rev[ci] += float(r["rev"])

    # accumulate cost buckets per column
    controllable = [0.0] * K
    beach = [0.0] * K
    ctrl_child = {c: [0.0] * K for c in CONTROLLABLE_CHILDREN}
    ctrl_other = [0.0] * K
    noncontrol = {name: [0.0] * K for name, _ in NONCONTROLLABLE_LINES}
    rpnl_to_nc = {rp: name for name, rp in NONCONTROLLABLE_LINES}
    pursuits = [0.0] * K
    for r in cost_rows:
        ci = month_col.get(int(r["m"]))
        if ci is None:
            continue
        c = float(r["cost"] or 0)
        rpnl, l1 = r["rpnl"], r["l1"]
        if rpnl == "Controllable IDC":
            controllable[ci] += c
            if l1 == "Beach":
                beach[ci] += c
            elif l1 in ctrl_child:
                ctrl_child[l1][ci] += c
            else:
                ctrl_other[ci] += c
        elif rpnl in rpnl_to_nc:
            noncontrol[rpnl_to_nc[rpnl]][ci] += c
        elif rpnl == "Pursuit and Market Development Cost":
            pursuits[ci] += c

    def pcts(series):
        return [round(100 * series[ci] / rev[ci], 1) if rev[ci] else None for ci in range(K)]

    nonbeach = [controllable[ci] - beach[ci] for ci in range(K)]
    nc_total = [sum(noncontrol[n][ci] for n, _ in NONCONTROLLABLE_LINES) for ci in range(K)]
    net = [controllable[ci] + nc_total[ci] for ci in range(K)]
    total = [net[ci] + pursuits[ci] for ci in range(K)]

    rows = [{"label": "Controllable IDC", "kind": "group", "indent": 0, "values": pcts(controllable)},
            {"label": "Beach", "kind": "sub", "indent": 1, "values": pcts(beach)},
            {"label": "Non Beach", "kind": "sub", "indent": 1, "values": pcts(nonbeach)}]
    for c in CONTROLLABLE_CHILDREN:
        rows.append({"label": c, "kind": "leaf", "indent": 2, "values": pcts(ctrl_child[c])})
    rows.append({"label": "Other", "kind": "leaf", "indent": 2, "values": pcts(ctrl_other)})
    rows.append({"label": "Non-Controllable IDC", "kind": "group", "indent": 0, "values": pcts(nc_total)})
    for name, _ in NONCONTROLLABLE_LINES:
        rows.append({"label": name, "kind": "sub", "indent": 1, "values": pcts(noncontrol[name])})
    rows.append({"label": "Net IDC", "kind": "subtotal", "indent": 0, "values": pcts(net)})
    rows.append({"label": "Pursuits and Market Development", "kind": "group", "indent": 0, "values": pcts(pursuits)})
    rows.append({"label": "Total IDC", "kind": "total", "indent": 0, "values": pcts(total)})
    rows.append({"label": "Total Revenue (USD M)", "kind": "footer", "indent": 0,
                 "values": [round(rev[ci] / 1e6, 1) if rev[ci] else None for ci in range(K)]})

    return {"grain": grain, "columns": [{"value": c["value"], "label": c["label"]} for c in cols],
            "rows": rows}


def _current_revenue(curr_months: list[int], filters: dict, email: str | None) -> float:
    """Headline revenue (slicer-filtered, current period) — the denominator for pp_impact."""
    rev_in, rev_p = _in_list("rev", REVENUE_CATS)
    rwhere, rparams = _where_for(filters, email)
    params = rparams + rev_p + [bigquery.ArrayQueryParameter("rcurr", "INT64", curr_months)]
    row = _rows(f"""
    SELECT {_REV_SUM.format(rev=rev_in, p='rcurr')} AS rev_c
    FROM {FACT} f
    {_joins_for(False, filters, email)}
    WHERE cal.month_start_date IN UNNEST(@rcurr) {rwhere}""", params)
    return float(row[0]["rev_c"]) if row else 0.0


def movers(dim: str = "level1", group: str = "all", grain: str = "monthly",
           period: int | None = None, email: str | None = None,
           filters: dict | None = None) -> dict:
    """Cost movement by an arbitrary dimension (idc_category_level1/level2 | region |
    org_type), scoped to a P&L category group (all | controllable | noncontrollable |
    pursuits). Direction/impact filtering is applied client-side on pp_impact."""
    if not configured():
        raise RuntimeError("IDC dataset not configured.")
    dim = dim if dim in MOVER_DIMS else "level1"
    expr, need_geo, need_org = MOVER_DIMS[dim]
    scope_cats = GROUP_SCOPES.get(group, IDC_COST_CATS)
    filters = filters or {}
    curr, prev, curr_months, prev_months, _ = _resolve(grain, period, email)
    where_sql, base_params = _where_for(filters, email)
    scope_in, scope_p = _in_list("scope", scope_cats)
    pp = base_params + scope_p + [
        bigquery.ArrayQueryParameter("curr", "INT64", curr_months),
        bigquery.ArrayQueryParameter("prev", "INT64", prev_months),
        bigquery.ArrayQueryParameter("allm", "INT64", curr_months + prev_months)]

    sql = f"""
    SELECT {expr} AS k,
      {_COST_SUM.format(cost=scope_in, p='curr')} AS cost_c,
      {_COST_SUM.format(cost=scope_in, p='prev')} AS cost_p
    FROM {FACT} f
    {_joins_for(need_geo, filters, email, need_org=need_org)}
    WHERE f.regional_pnl_category IN {scope_in}
      AND cal.month_start_date IN UNNEST(@allm) {where_sql}
    GROUP BY k"""

    rev_c = _current_revenue(curr_months, filters, email)
    rows = []
    for r in _rows(sql, pp):
        cc, cp = float(r["cost_c"]), float(r["cost_p"])
        delta = cc - cp
        rows.append({"category": r["k"], "cost": round(cc), "cost_prev": round(cp),
                     "delta": round(delta),
                     "pp_impact": round(100 * delta / rev_c, 2) if rev_c else None})
    rows.sort(key=lambda x: abs(x["delta"]), reverse=True)
    return {"dim": dim, "group": group, "grain": grain, "current": curr, "prev": prev,
            "current_label": period_label(curr, grain),
            "prev_label": period_label(prev, grain) if prev is not None else None,
            "drillable": dim == "level1", "rows": rows}


def filter_options() -> dict:
    """Distinct values for the slicers (region / market / org_type)."""
    regions = _rows(f"SELECT DISTINCT region FROM {GEO} WHERE TRIM(IFNULL(region,'')) != '' ORDER BY 1")
    orgs = _rows(f"SELECT DISTINCT org_type FROM {ORG} WHERE TRIM(IFNULL(org_type,'')) != '' ORDER BY 1")
    markets = _rows(f"SELECT DISTINCT market FROM {SALES} WHERE TRIM(IFNULL(market,'')) != '' ORDER BY 1")
    return {
        "region": [r["region"] for r in regions],
        "org_type": [r["org_type"] for r in orgs],
        "market": [r["market"] for r in markets],
    }


if __name__ == "__main__":
    print("configured:", configured(), "| periods:", periods()[:3])
    import json
    print(json.dumps(build_payload(), indent=2, default=str)[:1500])
