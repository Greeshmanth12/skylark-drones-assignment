"""
Business-intelligence metric functions.

These are plain, deterministic pandas functions — no LLM involved in
arithmetic. The agent's LLM layer decides *which* of these to call and how
to phrase the answer; it never computes a number itself. This split exists
specifically so numbers reported to a founder are always traceable to a
real aggregation over real rows, never a language-model guess.

Every function that returns a monetary/count total also returns the
`n_missing` / caveat context needed to state the result honestly (e.g.
"₹X across 40 deals with a recorded value; 12 more open deals have no
value on file").
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd


def _quarter_bounds(year: int, quarter: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    start_month = (quarter - 1) * 3 + 1
    start = pd.Timestamp(year=year, month=start_month, day=1)
    end = (start + pd.DateOffset(months=3)) - pd.Timedelta(days=1)
    return start, end


def current_quarter() -> tuple[int, int]:
    now = datetime.now()
    return now.year, (now.month - 1) // 3 + 1


# --------------------------------------------------------------------------
# Pipeline / sales
# --------------------------------------------------------------------------

def pipeline_summary(deals_df: pd.DataFrame, sector: str | None = None,
                      quarter: tuple[int, int] | None = None) -> dict:
    """Open pipeline: count, known value, weighted value (by Closure
    Probability where available), and a breakdown by stage group.
    Time-filtering uses Tentative Close Date, since Close Date (Actual) is
    populated for almost no rows in this dataset (see data-quality notes)."""
    df = deals_df[deals_df["deal_status"] == "Open"].copy()
    scope_notes = []

    if sector:
        df = df[df["sector"].fillna("").str.lower() == sector.lower()]
        scope_notes.append(f"sector = {sector}")

    if quarter:
        y, q = quarter
        start, end = _quarter_bounds(y, q)
        df = df[df["tentative_close_date"].between(start, end)]
        scope_notes.append(f"tentative close in Q{q} {y}")

    total_count = len(df)
    known_value = df["deal_value"].dropna()
    value_missing_count = int(df["deal_value"].isna().sum())

    prob_weight = {"High": 0.8, "Medium": 0.5, "Low": 0.2}
    weighted = df.assign(
        w=df["closure_probability"].map(prob_weight).fillna(0.35)  # neutral default for unset probability
    )
    weighted_value = float((weighted["deal_value"].fillna(0) * weighted["w"]).sum())

    by_stage = (
        df.groupby("deal_stage_group", dropna=False)
        .agg(deal_count=("deal_name", "count"), known_value=("deal_value", "sum"))
        .reset_index()
        .sort_values("known_value", ascending=False)
    )

    return {
        "scope": ", ".join(scope_notes) or "all open deals",
        "deal_count": total_count,
        "known_value_sum": float(known_value.sum()) if len(known_value) else 0.0,
        "deals_with_value_count": int(len(known_value)),
        "deals_missing_value_count": value_missing_count,
        "weighted_value_estimate": weighted_value,
        "by_stage_group": by_stage.to_dict("records"),
    }


def win_rate(deals_df: pd.DataFrame, sector: str | None = None) -> dict:
    """Win rate over deals that have reached a terminal state (Won or
    Dead/Lost). Open and On Hold deals are excluded from the denominator —
    including them would understate win rate for reasons that have nothing
    to do with sales performance (the deal just hasn't closed yet)."""
    df = deals_df.copy()
    if sector:
        df = df[df["sector"].fillna("").str.lower() == sector.lower()]
    terminal = df[df["deal_status"].isin(["Won", "Dead"])]
    won = int((terminal["deal_status"] == "Won").sum())
    dead = int((terminal["deal_status"] == "Dead").sum())
    total = won + dead
    return {
        "scope": sector or "all sectors",
        "won": won,
        "dead": dead,
        "total_decided": total,
        "win_rate_pct": round(100 * won / total, 1) if total else None,
        "excluded_open": int((df["deal_status"] == "Open").sum()),
        "excluded_on_hold": int((df["deal_status"] == "On Hold").sum()),
    }


def revenue_summary(deals_df: pd.DataFrame, sector: str | None = None,
                     quarter: tuple[int, int] | None = None) -> dict:
    """Closed-won revenue. Close Date (Actual) is used when present;
    otherwise falls back to Tentative Close Date, then Created Date, and
    every fallback used is counted so the caveat is quantified, not just
    asserted."""
    df = deals_df[deals_df["deal_status"] == "Won"].copy()
    if sector:
        df = df[df["sector"].fillna("").str.lower() == sector.lower()]

    df["effective_close_date"] = df["close_date_actual"]
    used_tentative = df["effective_close_date"].isna() & df["tentative_close_date"].notna()
    df.loc[used_tentative, "effective_close_date"] = df.loc[used_tentative, "tentative_close_date"]
    used_created = df["effective_close_date"].isna() & df["created_date"].notna()
    df.loc[used_created, "effective_close_date"] = df.loc[used_created, "created_date"]

    if quarter:
        y, q = quarter
        start, end = _quarter_bounds(y, q)
        df = df[df["effective_close_date"].between(start, end)]

    known_value = df["deal_value"].dropna()
    return {
        "scope": sector or "all sectors",
        "won_deal_count": len(df),
        "revenue_known": float(known_value.sum()),
        "deals_with_value_count": int(len(known_value)),
        "deals_missing_value_count": int(df["deal_value"].isna().sum()),
        "used_actual_close_date_count": int((~used_tentative & ~used_created & df["close_date_actual"].notna()).sum()),
        "used_tentative_close_date_count": int(used_tentative.sum()),
        "used_created_date_fallback_count": int(used_created.sum()),
    }


def sector_performance(deals_df: pd.DataFrame) -> pd.DataFrame:
    df = deals_df.copy()
    df["sector"] = df["sector"].fillna("Unspecified")
    agg = df.groupby("sector").agg(
        total_deals=("deal_name", "count"),
        open_deals=("deal_status", lambda s: (s == "Open").sum()),
        won_deals=("deal_status", lambda s: (s == "Won").sum()),
        dead_deals=("deal_status", lambda s: (s == "Dead").sum()),
        won_value=("deal_value", lambda s: s[df.loc[s.index, "deal_status"] == "Won"].sum()),
        open_value=("deal_value", lambda s: s[df.loc[s.index, "deal_status"] == "Open"].sum()),
    ).reset_index()
    denom = (agg["won_deals"] + agg["dead_deals"]).replace(0, float("nan"))
    agg["win_rate_pct"] = (100 * agg["won_deals"] / denom).round(1)
    return agg.sort_values("won_value", ascending=False)


def owner_performance(deals_df: pd.DataFrame) -> pd.DataFrame:
    df = deals_df.copy()
    df["owner_code"] = df["owner_code"].fillna("Unassigned")
    agg = df.groupby("owner_code").agg(
        total_deals=("deal_name", "count"),
        won_deals=("deal_status", lambda s: (s == "Won").sum()),
        dead_deals=("deal_status", lambda s: (s == "Dead").sum()),
        open_deals=("deal_status", lambda s: (s == "Open").sum()),
        won_value=("deal_value", lambda s: s[df.loc[s.index, "deal_status"] == "Won"].sum()),
    ).reset_index()
    return agg.sort_values("won_value", ascending=False)


def stale_open_deals(deals_df: pd.DataFrame, staleness_days: int = 60) -> pd.DataFrame:
    """Open deals whose Created Date is old but which haven't moved to a
    terminal stage — a common 'what's stuck' founder question. Uses
    Created Date since that's the most consistently populated date field."""
    df = deals_df[deals_df["deal_status"] == "Open"].copy()
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=staleness_days)
    stale = df[df["created_date"].notna() & (df["created_date"] < cutoff)]
    return stale.sort_values("created_date")[
        ["deal_name", "client_code", "owner_code", "sector", "deal_stage_name",
         "deal_value", "created_date", "tentative_close_date"]
    ]


# --------------------------------------------------------------------------
# Operations / work orders
# --------------------------------------------------------------------------

def execution_status_breakdown(wo_df: pd.DataFrame, sector: str | None = None) -> pd.DataFrame:
    df = wo_df.copy()
    if sector:
        df = df[df["sector"].fillna("").str.lower() == sector.lower()]
    df["execution_status"] = df["execution_status"].fillna("Not Recorded")
    return (
        df.groupby("execution_status")
        .agg(work_orders=("deal_name", "count"), contract_value=("amount_incl_gst", "sum"))
        .reset_index()
        .sort_values("work_orders", ascending=False)
    )


def billing_collections_summary(wo_df: pd.DataFrame, sector: str | None = None) -> dict:
    """Billing/collections health. `amount_receivable` is used as-provided
    (it's a masked pre-computed field); we cross-check it against
    billed - collected and flag rows where they disagree by a material
    amount, rather than silently trusting or silently recomputing it."""
    df = wo_df.copy()
    if sector:
        df = df[df["sector"].fillna("").str.lower() == sector.lower()]

    contract_value = float(df["amount_incl_gst"].fillna(0).sum())
    billed = float(df["billed_incl_gst"].fillna(0).sum())
    collected = float(df["collected_incl_gst"].fillna(0).sum())
    receivable_reported = float(df["amount_receivable"].fillna(0).sum())
    receivable_derived = billed - collected

    discrepancy = df.copy()
    discrepancy["derived_receivable"] = discrepancy["billed_incl_gst"].fillna(0) - discrepancy["collected_incl_gst"].fillna(0)
    discrepancy["diff"] = (discrepancy["amount_receivable"].fillna(0) - discrepancy["derived_receivable"]).abs()
    flagged = discrepancy[discrepancy["diff"] > 1000]

    return {
        "scope": sector or "all sectors",
        "work_order_count": len(df),
        "total_contract_value_incl_gst": contract_value,
        "total_billed_incl_gst": billed,
        "total_collected_incl_gst": collected,
        "receivable_as_reported": receivable_reported,
        "receivable_derived_billed_minus_collected": receivable_derived,
        "rows_with_receivable_discrepancy": len(flagged),
        "unbilled_contract_value": float(df["to_be_billed_incl_gst"].fillna(0).sum()),
    }


def ar_priority_accounts(wo_df: pd.DataFrame) -> pd.DataFrame:
    df = wo_df[wo_df["ar_priority"].notna()].copy()
    return df[["deal_name", "customer_code", "sector", "amount_receivable", "ar_priority",
               "invoice_status", "last_invoice_date"]].sort_values(
        "amount_receivable", ascending=False
    )


def sector_ops_health(wo_df: pd.DataFrame) -> pd.DataFrame:
    df = wo_df.copy()
    df["sector"] = df["sector"].fillna("Unspecified")
    agg = df.groupby("sector").agg(
        work_orders=("deal_name", "count"),
        completed=("execution_status", lambda s: (s == "Completed").sum()),
        ongoing=("execution_status", lambda s: (s == "Ongoing").sum()),
        stuck=("execution_status", lambda s: (s == "Paused/Stuck").sum()),
        contract_value=("amount_incl_gst", "sum"),
        collected_value=("collected_incl_gst", "sum"),
    ).reset_index()
    denom = agg["contract_value"].replace(0, float("nan"))
    agg["collection_rate_pct"] = (100 * agg["collected_value"] / denom).round(1)
    return agg.sort_values("contract_value", ascending=False)
