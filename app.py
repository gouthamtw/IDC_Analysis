"""IDC Pulse — Flask app (scaffold).

Standalone product for Indirect Cost intelligence, mirroring the URVE Pulse approach
(live BigQuery + Vertex, entitlement-aware). The layout/screens come from the provided
design (.dash) and the metric/data are wired in bq_engine once confirmed. Until then the
app boots and serves a placeholder so the skeleton is runnable end-to-end.
"""
import os
from flask import Flask, jsonify, render_template

app = Flask(__name__)

# Demo persona / entitlement scope (None => unrestricted). Real identity via IAP later.
DEMO_EMAIL = os.environ.get("IDC_DEMO_EMAIL") or None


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


@app.route("/api/summary")
def summary():
    """Placeholder until the IDC dataset + metric are wired into bq_engine.build_payload."""
    try:
        import bq_engine
        if not bq_engine.configured():
            return jsonify({"_mode": "placeholder",
                            "message": "IDC dataset not configured yet — awaiting source + metric."})
        payload = bq_engine.build_payload(email=DEMO_EMAIL)
        return jsonify({"_mode": "live", **payload})
    except Exception as e:  # noqa: BLE001 - scaffold resilience
        return jsonify({"_mode": "placeholder", "message": str(e)})


if __name__ == "__main__":
    # Port 5002 so it can run alongside URVE Pulse (5001).
    app.run(debug=True, port=int(os.environ.get("PORT", 5002)))
