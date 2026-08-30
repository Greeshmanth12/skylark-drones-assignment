"""
Leadership update generator.

Interpretation of "the agent should help prepare data for leadership
updates" (documented in the Decision Log): rather than a chat answer, this
produces a self-contained, copy-pasteable weekly/on-demand brief — headline
numbers across both boards, the risks a founder would actually want
flagged (stale pipeline, weak collections, AR priority accounts), and an
explicit data-quality footer, so leadership sees both the number and how
much to trust it. This is deliberately templated rather than freeform LLM
prose for the numbers section, for the same reason the chat agent doesn't
compute numbers itself: a leadership deck is exactly the artifact where a
plausible-but-wrong hallucinated figure does the most damage.
"""

from __future__ import annotations

from datetime import datetime

import bi_metrics as bm


def _fmt_inr(x: float | None) -> str:
    if x is None:
        return "—"
    if abs(x) >= 1e7:
        return f"₹{x/1e7:,.2f} Cr"
    if abs(x) >= 1e5:
        return f"₹{x/1e5:,.2f} L"
    return f"₹{x:,.0f}"


def generate_leadership_update(data) -> str:
    deals, wo = data.deals, data.work_orders

    sector_perf = bm.sector_performance(deals)
    ops_health = bm.sector_ops_health(wo)
    stale = bm.stale_open_deals(deals, staleness_days=60)
    ar = bm.ar_priority_accounts(wo)
    billing = bm.billing_collections_summary(wo)
    win = bm.win_rate(deals)

    total_open_value = deals.loc[deals["deal_status"] == "Open", "deal_value"].sum()
    total_won_value = deals.loc[deals["deal_status"] == "Won", "deal_value"].sum()

    lines = []
    lines.append(f"# Leadership Update — {datetime.now().strftime('%d %b %Y')}")
    lines.append("")
    lines.append("## Headline")
    lines.append(f"- Open pipeline: **{int((deals['deal_status']=='Open').sum())} deals**, known value **{_fmt_inr(total_open_value)}**")
    lines.append(f"- Closed-won to date: **{int((deals['deal_status']=='Won').sum())} deals**, known value **{_fmt_inr(total_won_value)}**")
    lines.append(f"- Overall win rate (decided deals only): **{win['win_rate_pct']}%** ({win['won']} won / {win['total_decided']} decided)")
    lines.append(f"- Work-order contract value: **{_fmt_inr(billing['total_contract_value_incl_gst'])}**, collected **{_fmt_inr(billing['total_collected_incl_gst'])}**, outstanding receivable **{_fmt_inr(billing['receivable_as_reported'])}**")
    lines.append("")

    lines.append("## Sector performance (by won value)")
    lines.append("| Sector | Open | Won | Win Rate | Won Value | Open Value |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for _, r in sector_perf.head(8).iterrows():
        wr = f"{r['win_rate_pct']}%" if r["win_rate_pct"] == r["win_rate_pct"] else "—"
        lines.append(f"| {r['sector']} | {r['open_deals']} | {r['won_deals']} | {wr} | {_fmt_inr(r['won_value'])} | {_fmt_inr(r['open_value'])} |")
    lines.append("")

    lines.append("## Delivery & collections health (by sector)")
    lines.append("| Sector | Work Orders | Completed | Stuck | Contract Value | Collection Rate |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for _, r in ops_health.head(8).iterrows():
        cr = f"{r['collection_rate_pct']}%" if r["collection_rate_pct"] == r["collection_rate_pct"] else "—"
        lines.append(f"| {r['sector']} | {r['work_orders']} | {r['completed']} | {r['stuck']} | {_fmt_inr(r['contract_value'])} | {cr} |")
    lines.append("")

    lines.append("## Flags for attention")
    if len(stale):
        lines.append(f"- **{len(stale)} open deals** have had no movement in 60+ days (oldest: "
                      f"{stale.iloc[0]['deal_name']}, created {stale.iloc[0]['created_date'].date() if stale.iloc[0]['created_date'] is not None else 'unknown'})")
    low_collection = ops_health[ops_health["collection_rate_pct"].fillna(100) < 20]
    if len(low_collection):
        names = ", ".join(low_collection["sector"].tolist())
        lines.append(f"- **Collection rate below 20%** in: {names} — worth a billing/collections review")
    if len(ar):
        top_ar = ar.iloc[0]
        lines.append(f"- **{len(ar)} accounts flagged AR priority**, largest outstanding: {top_ar['deal_name']} "
                      f"({_fmt_inr(top_ar['amount_receivable'])})")
    if not (len(stale) or len(low_collection) or len(ar)):
        lines.append("- No major red flags detected in this pass.")
    lines.append("")

    lines.append("## Data caveats")
    lines.append(f"- {data.deals_report.missing_value_field_pct.get('deal_value', 0)}% of deals have no recorded deal value — pipeline/revenue totals above are computed only over deals with a known value and likely understate the true total.")
    lines.append(f"- {data.deals_report.missing_value_field_pct.get('closure_probability', 0)}% of open deals have no closure probability set — treat weighted pipeline estimates as directional.")
    lines.append("- Deals and Work Orders are not joined at the individual-deal level: the masked deal-name aliases are reused across multiple distinct client companies, so a name-based match would misattribute revenue. Sector-level comparison is used instead.")
    lines.append(f"- Source: {data.deals_report.notes[0] if data.deals_report.notes else 'monday.com'}")

    return "\n".join(lines)
