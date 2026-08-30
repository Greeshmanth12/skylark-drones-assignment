"""
Data layer: the single place that turns raw board rows (from monday.com or,
in demo mode, a local file) into the two canonical DataFrames the rest of
the agent works with — `deals_df` and `work_orders_df` — plus a structured
data-quality report.

Demo mode exists so the prototype is testable without a monday.com account:
if MONDAY_API_TOKEN isn't set, or DEMO_MODE=1 is set explicitly, this reads
the same-shaped data from local files instead of the live API. Every other
line of code downstream (cleaning, BI metrics, the agent) is identical
either way — only the source of raw rows changes. This is what "do not
hardcode CSV data" means in practice: the CSV path exists solely as a local
fallback data source behind the same interface as the live API, not as a
shortcut that bypasses monday.com when monday.com is actually configured.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import pandas as pd

from board_schema import (
    DEAL_BOARD_ALIASES, DEAL_STAGE_GROUPS, DEAL_STAGE_UNPREFIXED_ALIASES,
    DEAL_STATUS_CANONICAL, EXECUTION_STATUS_CANONICAL, PROBABILITY_CANONICAL,
    WORK_ORDER_BOARD_ALIASES,
)
from data_cleaning import (
    canonicalize_category, clean_date, clean_number, clean_text,
    drop_exact_duplicates, map_columns, parse_multi_value, strip_junk_rows,
)
from monday_client import MondayClient

DEMO_DEAL_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "Deal_funnel_Data.xlsx")
DEMO_WO_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "Work_Order_Tracker_Data.xlsx")

DEAL_BOARD_NAME_HINT = "Deal"
WORK_ORDER_BOARD_NAME_HINT = "Work Order"


@dataclass
class DataQualityReport:
    board: str
    rows_ingested: int = 0
    junk_rows_dropped: int = 0
    exact_duplicates_dropped: int = 0
    unmapped_columns: list[str] = field(default_factory=list)
    missing_value_field_pct: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _is_live_mode() -> bool:
    if os.environ.get("DEMO_MODE") == "1":
        return False
    return bool(os.environ.get("MONDAY_API_TOKEN"))


def _load_raw_rows(board_hint: str, demo_file: str, demo_sheet: str, demo_header: int) -> tuple[list[dict], str]:
    """Returns (rows, source_label)."""
    if _is_live_mode():
        client = MondayClient()
        board_id = client.find_board_id(board_hint)
        if not board_id:
            raise RuntimeError(
                f"No monday.com board found with '{board_hint}' in its name. "
                f"Confirm the board exists and the API token's account has access."
            )
        items = client.get_all_items(board_id)
        name_col = "Deal Name" if board_hint == DEAL_BOARD_NAME_HINT else "Deal name masked"
        rows = client.items_to_rows(items, name_col)
        return rows, f"monday.com board '{board_hint}' (live)"
    else:
        df = pd.read_excel(demo_file, sheet_name=demo_sheet, header=demo_header)
        return df.to_dict("records"), f"local demo file (offline/no MONDAY_API_TOKEN set)"


# --------------------------------------------------------------------------
# Deals board
# --------------------------------------------------------------------------

def load_deals() -> tuple[pd.DataFrame, DataQualityReport]:
    rows, source = _load_raw_rows(DEAL_BOARD_NAME_HINT, DEMO_DEAL_FILE, "Deal tracker", 0)
    raw_df = pd.DataFrame(rows)
    report = DataQualityReport(board="Deals")
    report.rows_ingested = len(raw_df)
    report.notes.append(f"Source: {source}")

    raw_df, junk = strip_junk_rows(raw_df)
    report.junk_rows_dropped = junk

    mapping, unmapped = map_columns(list(raw_df.columns), DEAL_BOARD_ALIASES)
    report.unmapped_columns = unmapped
    df = raw_df.rename(columns=mapping)[[c for c in mapping.values()]].copy()

    df["deal_name"] = df["deal_name"].map(clean_text)
    df["owner_code"] = df["owner_code"].map(clean_text)
    df["client_code"] = df["client_code"].map(clean_text)
    df["deal_status_raw"] = df["deal_status"]
    df["deal_status"] = df["deal_status"].map(lambda v: canonicalize_category(v, DEAL_STATUS_CANONICAL))
    df["closure_probability"] = df["closure_probability"].map(lambda v: canonicalize_category(v, PROBABILITY_CANONICAL))
    df["deal_value"] = df["deal_value"].map(clean_number)
    df["deal_value_missing"] = df["deal_value"].isna()
    df["close_date_actual"] = df["close_date_actual"].map(clean_date)
    df["tentative_close_date"] = df["tentative_close_date"].map(clean_date)
    df["created_date"] = df["created_date"].map(clean_date)
    df["sector"] = df["sector"].map(clean_text)
    df["product_list"] = df["product_deal"].map(parse_multi_value)

    df["deal_stage_raw"] = df["deal_stage"].map(clean_text)

    def _stage_lookup(raw: str | None):
        if raw is None:
            return (None, None, None)
        m = re.match(r"^([A-Za-z])\.\s*(.+)$", raw)
        letter, label = (m.group(1), m.group(2)) if m else (None, None)
        if letter and letter.upper() in DEAL_STAGE_GROUPS:
            name, group = DEAL_STAGE_GROUPS[letter.upper()]
            return (letter.upper(), name, group)
        alias = DEAL_STAGE_UNPREFIXED_ALIASES.get(raw.strip().lower())
        if alias:
            return (alias[0], alias[1], alias[2])
        return (None, raw, "Unclassified")

    stage_info = df["deal_stage_raw"].map(_stage_lookup)
    df["deal_stage_letter"] = stage_info.map(lambda t: t[0])
    df["deal_stage_name"] = stage_info.map(lambda t: t[1])
    df["deal_stage_group"] = stage_info.map(lambda t: t[2])

    df, dupes = drop_exact_duplicates(df)
    report.exact_duplicates_dropped = dupes

    # Row-level quality flags (surfaced to the agent, never silently swallowed)
    def _row_flags(r):
        flags = []
        if not r["deal_name"]:
            flags.append("missing_deal_name")
        if not r["deal_status"]:
            flags.append("missing_status")
        if r["deal_value_missing"]:
            flags.append("missing_deal_value")
        if not r["sector"]:
            flags.append("missing_sector")
        if not r["owner_code"]:
            flags.append("missing_owner")
        if r["deal_stage_group"] == "Unclassified":
            flags.append("unrecognized_stage")
        return flags

    df["quality_flags"] = df.apply(_row_flags, axis=1)

    for field_name in ["deal_value", "sector", "owner_code", "deal_status", "closure_probability"]:
        pct = 100.0 * df[field_name].isna().mean() if df[field_name].dtype != object or True else 0.0
        report.missing_value_field_pct[field_name] = round(float(df[field_name].isna().mean() * 100), 1)

    if report.missing_value_field_pct.get("deal_value", 0) > 20:
        report.notes.append(
            f"{report.missing_value_field_pct['deal_value']}% of deals have no recorded value — "
            "revenue/pipeline-value figures below are computed only over deals with a known value "
            "and will understate true totals. Deal count is reported alongside value for this reason."
        )
    if report.missing_value_field_pct.get("closure_probability", 0) > 50:
        report.notes.append(
            f"{report.missing_value_field_pct['closure_probability']}% of deals have no closure "
            "probability set — weighted-pipeline estimates should be read as directional, not precise."
        )
    non_null_close_a = df["close_date_actual"].notna().sum()
    if non_null_close_a < 0.2 * len(df):
        report.notes.append(
            "'Close Date (Actual)' is populated on very few rows, including most 'Won' deals — "
            "time-based cuts on closed deals use Tentative Close Date or Created Date as a fallback "
            "and should be treated as approximate."
        )

    return df, report


# --------------------------------------------------------------------------
# Work orders board
# --------------------------------------------------------------------------

def load_work_orders() -> tuple[pd.DataFrame, DataQualityReport]:
    rows, source = _load_raw_rows(WORK_ORDER_BOARD_NAME_HINT, DEMO_WO_FILE, "work order tracker", 1)
    raw_df = pd.DataFrame(rows)
    report = DataQualityReport(board="Work Orders")
    report.rows_ingested = len(raw_df)
    report.notes.append(f"Source: {source}")

    raw_df, junk = strip_junk_rows(raw_df)
    report.junk_rows_dropped = junk

    mapping, unmapped = map_columns(list(raw_df.columns), WORK_ORDER_BOARD_ALIASES)
    report.unmapped_columns = unmapped
    df = raw_df.rename(columns=mapping)[[c for c in mapping.values()]].copy()

    text_fields = [
        "deal_name", "customer_code", "serial_no", "nature_of_work", "document_type",
        "owner_code", "sector", "type_of_work", "has_skylark_platform", "latest_invoice_no",
        "ar_priority", "invoice_status", "expected_billing_month", "actual_billing_month",
        "actual_collection_month", "wo_status_billed", "collection_status", "billing_status",
        "last_recurring_month",
    ]
    for f in text_fields:
        df[f] = df[f].map(clean_text)

    df["execution_status_raw"] = df["execution_status"]
    df["execution_status"] = df["execution_status"].map(
        lambda v: canonicalize_category(v, EXECUTION_STATUS_CANONICAL)
    )

    date_fields = [
        "data_delivery_date", "po_loi_date", "probable_start_date", "probable_end_date",
        "last_invoice_date", "collection_date",
    ]
    for f in date_fields:
        df[f] = df[f].map(clean_date)

    money_fields = [
        "amount_excl_gst", "amount_incl_gst", "billed_excl_gst", "billed_incl_gst",
        "collected_incl_gst", "to_be_billed_excl_gst", "to_be_billed_incl_gst",
        "amount_receivable",
    ]
    for f in money_fields:
        df[f] = df[f].map(clean_number)

    qty_fields = ["qty_ops", "qty_po", "qty_billed", "qty_balance"]
    for f in qty_fields:
        df[f] = df[f].map(clean_number)

    df, dupes = drop_exact_duplicates(df)
    report.exact_duplicates_dropped = dupes

    def _row_flags(r):
        flags = []
        if not r["deal_name"]:
            flags.append("missing_deal_name")
        if not r["execution_status"]:
            flags.append("missing_execution_status")
        if pd.isna(r["amount_incl_gst"]):
            flags.append("missing_contract_value")
        if not r["sector"]:
            flags.append("missing_sector")
        return flags

    df["quality_flags"] = df.apply(_row_flags, axis=1)

    for field_name in ["amount_incl_gst", "collected_incl_gst", "execution_status"]:
        report.missing_value_field_pct[field_name] = round(float(df[field_name].isna().mean() * 100), 1)

    for col in ["expected_billing_month", "actual_collection_month", "collection_status", "collection_date"]:
        if col in df.columns and df[col].isna().mean() > 0.95:
            report.notes.append(
                f"'{col.replace('_', ' ').title()}' is essentially unused on this board "
                f"({round(df[col].isna().mean()*100)}% blank) — treated as not-yet-adopted "
                "tracking rather than a per-row data gap."
            )

    return df, report


# --------------------------------------------------------------------------
# Cross-board linkage
# --------------------------------------------------------------------------
#
# IMPORTANT DATA-QUALITY FINDING: "Deal Name" is a masked alias (cartoon /
# anime character names), and the masking is NOT one-alias-per-company —
# e.g. "Sakura" is reused across 21 distinct Client Codes in the Deals
# board alone. Client Code (COMPANY###) and the Work Orders board's
# Customer Code (WOCOMPANY_###) also use independent numbering schemes
# with no shared identifier. The practical consequence: there is no key in
# this data that safely joins an individual work order to an individual
# deal record. A naive name-join silently cross-links unrelated companies
# that happen to share an alias — confirmed on ~1 in 4 names in this
# dataset — which would make any per-deal revenue-vs-pipeline number
# actively wrong, not just approximate.
#
# We therefore do NOT expose a row-level join as a default. Cross-board
# questions ("how's energy sector pipeline vs delivery") are answered by
# aggregating each board independently by sector/time and comparing the
# aggregates — which sidesteps the identity-collision problem entirely.
# A best-effort name lookup is offered for cases where the user names a
# specific deal, but every result is labeled with its ambiguity level so
# the agent (and the user) know when to trust it.

def deal_name_ambiguity(deals_df: pd.DataFrame) -> pd.Series:
    """Map deal_name -> count of distinct client codes sharing that name.
    A value of 1 means the name safely identifies one company; >1 means
    matching on that name alone is unreliable."""
    return deals_df.groupby("deal_name")["client_code"].nunique()


def lookup_deal_by_name(deals_df: pd.DataFrame, name: str) -> dict:
    """Best-effort lookup for a single named deal/company. Always reports
    whether the name is ambiguous (shared by multiple distinct companies)
    so callers can decide whether to trust a single-record answer or ask
    the user to disambiguate by Client Code."""
    key = name.strip().lower()
    matches = deals_df[deals_df["deal_name"].fillna("").str.strip().str.lower() == key]
    distinct_clients = matches["client_code"].dropna().nunique()
    return {
        "query": name,
        "matches": matches,
        "distinct_companies_sharing_this_name": distinct_clients,
        "ambiguous": distinct_clients > 1,
    }


def sector_aggregate_comparison(deals_df: pd.DataFrame, wo_df: pd.DataFrame) -> pd.DataFrame:
    """Sector-level view combining pipeline (Deals) and delivery/billing
    (Work Orders) without requiring a row-level identity join."""
    pipe = (
        deals_df[deals_df["deal_status"] == "Open"]
        .groupby("sector", dropna=False)
        .agg(
            open_deal_count=("deal_name", "count"),
            open_pipeline_value=("deal_value", "sum"),
        )
    )
    won = (
        deals_df[deals_df["deal_status"] == "Won"]
        .groupby("sector", dropna=False)
        .agg(won_deal_count=("deal_name", "count"), won_value=("deal_value", "sum"))
    )
    delivery = wo_df.groupby("sector", dropna=False).agg(
        work_order_count=("deal_name", "count"),
        contract_value_incl_gst=("amount_incl_gst", "sum"),
        billed_value_incl_gst=("billed_incl_gst", "sum"),
        collected_value_incl_gst=("collected_incl_gst", "sum"),
    )
    out = pipe.join(won, how="outer").join(delivery, how="outer")
    out.index = out.index.fillna("Unspecified")
    return out.reset_index().rename(columns={"index": "sector"})
