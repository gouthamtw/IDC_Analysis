"""
IDC Pulse — AI insight builder.

Takes the pre-computed IDC payload (from bq_engine) and turns it into structured,
quantified insights via Gemini on Vertex. The model NEVER invents numbers — it only
narrates the aggregates we feed it. Mirrors the URVE Pulse narrative pattern.

Insight framing: IDC % is an OVERHEAD ratio, so LOWER is better. A RISE in IDC %
is adverse; the insight explains which idc_category_level2 drove the move and how to fix.
"""
from __future__ import annotations

import json

import llm

INSIGHT_KEYS = ["headline", "group_commentary", "what_changed", "where_shifted",
                "why_categories", "how_to_fix", "flags"]

PLAYBOOK = """You are the Indirect Cost (IDC) analyst for Thoughtworks.

Definitions:
- IDC % = IDC Cost / Revenue. It is an OVERHEAD ratio: LOWER is better. A RISE in IDC %
  is ADVERSE (overhead grew faster than revenue); a FALL is FAVOURABLE.
- IDC Cost buckets (regional_pnl_category): Controllable IDC, IT / Seat cost allocation,
  Standard cost Allocation Variance, Vacation expense, Pursuit and Market Development Cost.
- Revenue buckets: Client Expense Reimbursement, Other Revenue, PS Revenue.
- The IDC % splits into three P&L category GROUPS, each shown as % of revenue:
  Controllable IDC, Non-Controllable (IT/Seat + Standard cost Variance + Vacation),
  and Pursuit & Market Development. These three sum to the overall IDC %.
- idc_category_level1 (e.g. Leave, Beach, Revenue Growth, People & Org, Operations) and
  idc_category_level2 decompose the IDC Cost numerator into drivers.
- "pp" = percentage points of IDC %. A category's pp_impact is its cost delta expressed
  as pp of IDC % (revenue held at the current month).

Analysis rules:
1. Lead with the overall IDC % move (current vs previous month) in pp, with the absolute
   IDC % values and the $ cost / $ revenue behind it.
2. Decompose the move: name the specific idc_category_level2 categories that drove it,
   each with its $ delta and pp_impact. Distinguish drivers that PUSHED IDC % UP
   (cost rose) from those that PULLED it DOWN (cost fell).
3. Separate a numerator effect (IDC cost changed) from a denominator effect (revenue
   changed) when revenue moved materially — a rising IDC % can come from falling revenue
   even if cost held.
4. WHERE: name the regions with the largest adverse pp moves.
5. Recommendations must be concrete, prioritised, and tied to the actual drivers — e.g.
   if Leave drove the rise, address leave accrual/seasonality; if Pursuits/Market
   Development rose, question pipeline ROI; if a Variance bucket spiked, flag it for FP&A.
6. Ignore the '(unmapped)'/'(none)' buckets except to note data-quality if they are large.
Be specific and quantified. Do not invent numbers beyond the data provided.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "group_commentary": {"type": "array", "items": {"type": "object", "properties": {
            "group": {"type": "string"},
            "trend": {"type": "string"},
            "comment": {"type": "string"},
        }, "required": ["group", "trend", "comment"]}},
        "what_changed": {"type": "array", "items": {"type": "string"}},
        "where_shifted": {"type": "array", "items": {"type": "string"}},
        "why_categories": {"type": "array", "items": {"type": "string"}},
        "how_to_fix": {"type": "array", "items": {"type": "string"}},
        "flags": {"type": "array", "items": {"type": "string"}},
    },
    "required": INSIGHT_KEYS,
}


def _focus(payload: dict) -> dict:
    """Trim the payload to the signal the model needs (drop unmapped noise, cap lists)."""
    o = payload["overall"]
    regions = [r for r in payload["by_region"]
               if r["region"] not in ("(unmapped)", None) and r["idc_pct"] is not None]
    regions = sorted(regions, key=lambda r: abs(r.get("delta_pp") or 0), reverse=True)
    cats2 = [c for c in payload["category_movement"] if c["category"] not in ("(none)",)]
    cats1 = [c for c in payload.get("category_movement_l1", [])
             if c["category"] not in ("(none)",)]
    return {
        "current_month": payload["current_label"],
        "previous_month": payload["prev_label"],
        "filters": payload.get("filters") or "none (company-wide)",
        "overall": {
            "idc_pct": o["idc_pct"], "idc_pct_prev": o["idc_pct_prev"],
            "idc_pct_delta_pp": o["delta_pp"],
            "idc_cost": o["idc_cost"], "idc_cost_prev": o["idc_cost_prev"],
            "revenue": o["revenue"], "revenue_prev": o["revenue_prev"],
        },
        "category_groups": [
            {"group": g["group"], "pct": g["pct"], "pct_prev": g["pct_prev"],
             "delta_pp": g["delta_pp"]}
            for g in payload.get("category_groups", [])
        ],
        "region_movement": [
            {"region": r["region"], "idc_pct": r["idc_pct"],
             "idc_pct_prev": r["idc_pct_prev"], "delta_pp": r["delta_pp"]}
            for r in regions
        ],
        "idc_category_level1_movement": [
            {"category": c["category"], "cost": c["cost"], "cost_prev": c["cost_prev"],
             "delta": c["delta"], "pp_impact": c["pp_impact"]}
            for c in cats1[:10]
        ],
        "idc_category_level2_movement": [
            {"category": c["category"], "cost": c["cost"], "cost_prev": c["cost_prev"],
             "delta": c["delta"], "pp_impact": c["pp_impact"]}
            for c in cats2[:12]
        ],
    }


def build_insights(payload: dict, email: str | None = None) -> dict:
    """Return the structured IDC insight dict for a payload."""
    data = _focus(payload)
    prompt = f"""{PLAYBOOK}

Here are the pre-computed IDC numbers for {data['current_month']} vs {data['previous_month']}.
Active filters: {data['filters']}.

DATA (JSON):
{json.dumps(data, default=str, indent=2)}

Write the IDC intelligence as STRICT JSON with exactly these keys:
- "headline": one sentence — the IDC % move with direction (adverse/favourable), the pp
  change, and the single biggest driver category.
- "group_commentary": one object PER category group in category_groups (Controllable IDC,
  Non-Controllable, Pursuit & Market Development), in that order. Each object has:
    "group"  : the group name,
    "trend"  : the MoM trend as "<prev_pct>% > <pct>%" (e.g. "12.55% > 11.67%"),
    "comment": 1-2 sentences explaining the driver of that group's move, naming the
               specific idc_category_level1/level2 lines and $ amounts behind it
               (this mirrors the IDC Review deck's per-category commentary).
- "what_changed": 2-3 bullets on the overall IDC % move (pp, absolute %, $cost vs $revenue,
  and whether it's a cost effect or a revenue effect).
- "where_shifted": 2-3 bullets naming the regions with the largest adverse/favourable
  pp moves, with numbers.
- "why_categories": 3-5 bullets naming the specific idc_category_level2 drivers, each with
  its $ delta and pp_impact, separating what pushed IDC % up vs down.
- "how_to_fix": 3-5 concrete, prioritised actions tied to the actual drivers, tagged
  [Immediate]/[This month]/[Watch].
- "flags": short status tags (e.g. "idc_pct_rising","leave_surge","revenue_drop",
  "pursuits_up","variance_spike").
Return ONLY the JSON object."""

    out = llm.generate_json(prompt, system="You are a precise indirect-cost analyst.",
                            schema=SCHEMA, model=llm.MODEL, temperature=0.2)
    if isinstance(out, list):
        out = out[0] if out else {}
    for k in INSIGHT_KEYS:
        out.setdefault(k, [] if k != "headline" else "")
    return out


if __name__ == "__main__":
    import bq_engine
    p = bq_engine.build_payload(period=20260401)
    print(json.dumps(build_insights(p), indent=2))
