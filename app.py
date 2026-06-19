"""IDC Pulse — Flask app.

Standalone Indirect-Cost intelligence product, mirroring the URVE Pulse approach
(live BigQuery + Vertex Gemini). Serves an IDC % review page with AI insights:
what moved, which idc_category_level2 drove it, and how to fix.
"""
import os
from flask import Flask, jsonify, render_template, request

import fcache
import service

app = Flask(__name__)

# Demo persona / entitlement scope (None => unrestricted). Real identity via IAP later.
DEMO_EMAIL = os.environ.get("IDC_DEMO_EMAIL") or None


def _filters_from_request() -> dict:
    """region / market / org_type from the query string (repeatable params)."""
    out = {}
    for dim in ("region", "market", "org_type",
                "idc_category_level1", "idc_category_level2"):
        vals = request.args.getlist(dim)
        if vals:
            out[dim] = vals if len(vals) > 1 else vals[0]
    return out


def _period_from_request():
    p = request.args.get("period")
    return int(p) if p and p.isdigit() else None


def _grain_from_request():
    g = (request.args.get("grain") or "monthly").lower()
    return g if g in ("monthly", "quarterly", "yearly") else "monthly"


def _get_payload(grain, period, filters):
    return service.get_payload(grain, period, filters, DEMO_EMAIL)


@app.after_request
def _no_cache_html(resp):
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/healthz")
def healthz():
    return jsonify({"status": "ok", "app": "idc-pulse"})


@app.route("/api/cache")
def api_cache():
    """Cache + source-freshness visibility."""
    return jsonify(fcache.stats())


@app.route("/api/periods")
def api_periods():
    """Period list + slicer options to populate the controls."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        grain = _grain_from_request()
        pers = service.get_periods(grain, DEMO_EMAIL)
        return jsonify({"_mode": "live", "grain": grain,
                        "periods": [{"value": p["value"], "label": p["label"]} for p in pers],
                        "grains": list(bq_engine.GRAINS),
                        "filters": service.get_filter_options()})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/summary")
def api_summary():
    """KPI payload: overall IDC %, by region, and idc_category_level2 movement."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        payload = _get_payload(_grain_from_request(), _period_from_request(),
                               _filters_from_request())
        return jsonify({"_mode": "live", **payload})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/movers")
def api_movers():
    """'What moved it' — cost movement by dimension (level1/level2/region/org_type),
    scoped to a P&L category group (all/controllable/noncontrollable/pursuits)."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        dim = (request.args.get("dim") or "level1").lower()
        group = (request.args.get("group") or "all").lower()
        out = service.get_movers(dim, group, _grain_from_request(), _period_from_request(),
                                 _filters_from_request(), DEMO_EMAIL)
        return jsonify({"_mode": "live", **out})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/statement")
def api_statement():
    """Hierarchical IDC % statement across the trailing N periods (the deck's IDC % table)."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        n = request.args.get("cols")
        n = int(n) if n and n.isdigit() else 3
        out = service.get_statement(_grain_from_request(), _period_from_request(),
                                    max(1, min(n, 12)), _filters_from_request(), DEMO_EMAIL)
        return jsonify({"_mode": "live", **out})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/breakdowns")
def api_breakdowns():
    """All four driver breakdowns at once (region, org_type, level1, level2), scoped to the
    current Type-of-IDC group + active filters — powers the click-to-scope explorer."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        group = (request.args.get("group") or "all").lower()
        grain, period, filters = _grain_from_request(), _period_from_request(), _filters_from_request()
        dims = {"region": "region", "org_type": "org_type",
                "level1": "idc_category_level1", "level2": "idc_category_level2"}
        out = {}
        for key, dim in dims.items():
            # don't break a panel down by a dimension that's already pinned in the scope
            if dim in filters:
                out[key] = {"rows": [], "pinned": True}
            else:
                m = service.get_movers(key, group, grain, period, filters, DEMO_EMAIL)
                out[key] = {"rows": m["rows"], "pinned": False}
        return jsonify({"_mode": "live", "group": group, **out})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/drill")
def api_drill():
    """Drill-down: idc_category_level2 movement within a clicked idc_category_level1."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        level1 = request.args.get("level1")
        if not level1:
            return jsonify({"_mode": "error", "message": "level1 is required"})
        grain, period, filters = _grain_from_request(), _period_from_request(), _filters_from_request()
        out = service.get_drill(level1, grain, period, filters, DEMO_EMAIL)
        return jsonify({"_mode": "live", **out})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


@app.route("/api/insights")
def api_insights():
    """AI insights: what moved, which category drove it, how to fix."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder", "message": "IDC dataset not configured."})
        grain, period, filters = _grain_from_request(), _period_from_request(), _filters_from_request()
        payload = _get_payload(grain, period, filters)
        insight = service.get_insight(grain, payload, filters, DEMO_EMAIL)
        return jsonify({"_mode": "live",
                        "current_label": payload["current_label"],
                        "prev_label": payload["prev_label"],
                        **insight})
    except Exception as e:  # noqa: BLE001
        return jsonify({"_mode": "error", "message": str(e)})


if __name__ == "__main__":
    # Port 5002 so it can run alongside URVE Pulse (5001).
    app.run(debug=True, port=int(os.environ.get("PORT", 5002)))
