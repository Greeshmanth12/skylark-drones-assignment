"""
Board schema configuration.

Monday.com lets each workspace name/reorder columns differently, and item names
map to the board's "name" column. Rather than hardcoding column IDs (which are
opaque, board-specific strings assigned at creation), we match on column
*title* (case/whitespace-insensitive, tolerant of minor punctuation drift).
This means the agent survives someone re-ordering columns, renaming a board,
or importing the same CSVs into a freshly created board with new column IDs.

If titles drift more than that (e.g. a column gets renamed outright), the
mapper falls back to fuzzy substring matching and, failing that, surfaces a
clear "unmapped column" warning instead of silently dropping data.
"""

from __future__ import annotations

# --- Deal Funnel board -------------------------------------------------

DEAL_BOARD_ALIASES = {
    "deal_name": ["deal name", "name"],
    "owner_code": ["owner code", "owner", "bd/kam personnel code"],
    "client_code": ["client code", "customer code", "customer name code"],
    "deal_status": ["deal status", "status"],
    "close_date_actual": ["close date (a)", "close date actual", "actual close date"],
    "closure_probability": ["closure probability", "probability"],
    "deal_value": ["masked deal value", "deal value", "value"],
    "tentative_close_date": ["tentative close date", "expected close date"],
    "deal_stage": ["deal stage", "stage"],
    "product_deal": ["product deal", "product", "products"],
    "sector": ["sector/service", "sector", "service"],
    "created_date": ["created date", "date created"],
}

# Deal Stage values follow a lettered pipeline. We keep the letter (sort key)
# and derive a stage_group bucket used for pipeline health / funnel metrics.
DEAL_STAGE_GROUPS = {
    "A": ("Lead Generated", "Top of Funnel"),
    "B": ("Sales Qualified Leads", "Top of Funnel"),
    "C": ("Demo Done", "Mid Funnel"),
    "D": ("Feasibility", "Mid Funnel"),
    "E": ("Proposal/Commercials Sent", "Mid Funnel"),
    "F": ("Negotiations", "Late Funnel"),
    "G": ("Project Won", "Won"),
    "H": ("Work Order Received", "Won"),
    "I": ("POC", "Mid Funnel"),
    "J": ("Invoice sent", "Won"),
    "K": ("Amount Accrued", "Won"),
    "L": ("Project Lost", "Lost"),
    "M": ("Projects On Hold", "On Hold"),
    "N": ("Not relevant at the moment", "Disqualified"),
    "O": ("Not Relevant at all", "Disqualified"),
}
# "Project Completed" appears without a letter prefix in the source data —
# treated as an alias of stage H/Won-delivered.
DEAL_STAGE_UNPREFIXED_ALIASES = {
    "project completed": ("Z", "Project Completed", "Won"),
}

DEAL_STATUS_CANONICAL = {
    "won": "Won",
    "dead": "Dead",
    "lost": "Dead",
    "open": "Open",
    "on hold": "On Hold",
    "onhold": "On Hold",
}

PROBABILITY_CANONICAL = {"high": "High", "medium": "Medium", "med": "Medium", "low": "Low"}

# --- Work Order Tracker board -------------------------------------------

WORK_ORDER_BOARD_ALIASES = {
    "deal_name": ["deal name masked", "deal name", "name"],
    "customer_code": ["customer name code", "customer code"],
    "serial_no": ["serial #", "serial no", "serial number"],
    "nature_of_work": ["nature of work"],
    "last_recurring_month": ["last executed month of recurring project"],
    "execution_status": ["execution status"],
    "data_delivery_date": ["data delivery date"],
    "po_loi_date": ["date of po/loi", "po/loi date"],
    "document_type": ["document type"],
    "probable_start_date": ["probable start date"],
    "probable_end_date": ["probable end date"],
    "owner_code": ["bd/kam personnel code", "owner code"],
    "sector": ["sector"],
    "type_of_work": ["type of work"],
    "has_skylark_platform": [
        "is any skylark software platform part of the client deliverables in this deal?",
        "skylark platform involved",
    ],
    "last_invoice_date": ["last invoice date"],
    "latest_invoice_no": ["latest invoice no."],
    "amount_excl_gst": ["amount in rupees (excl of gst) (masked)"],
    "amount_incl_gst": ["amount in rupees (incl of gst) (masked)"],
    "billed_excl_gst": ["billed value in rupees (excl of gst.) (masked)"],
    "billed_incl_gst": ["billed value in rupees (incl of gst.) (masked)"],
    "collected_incl_gst": ["collected amount in rupees (incl of gst.) (masked)"],
    "to_be_billed_excl_gst": ["amount to be billed in rs. (exl. of gst) (masked)"],
    "to_be_billed_incl_gst": ["amount to be billed in rs. (incl. of gst) (masked)"],
    "amount_receivable": ["amount receivable (masked)"],
    "ar_priority": ["ar priority account"],
    "qty_ops": ["quantity by ops"],
    "qty_po": ["quantities as per po"],
    "qty_billed": ["quantity billed (till date)"],
    "qty_balance": ["balance in quantity"],
    "invoice_status": ["invoice status"],
    "expected_billing_month": ["expected billing month"],
    "actual_billing_month": ["actual billing month"],
    "actual_collection_month": ["actual collection month"],
    "wo_status_billed": ["wo status (billed)"],
    "collection_status": ["collection status"],
    "collection_date": ["collection date"],
    "billing_status": ["billing status"],
}

EXECUTION_STATUS_CANONICAL = {
    "completed": "Completed",
    "not started": "Not Started",
    "executed until current month": "Executed until current month",
    "ongoing": "Ongoing",
    "pause / struck": "Paused/Stuck",
    "pause/struck": "Paused/Stuck",
    "partial completed": "Partially Completed",
    "details pending from client": "Details Pending from Client",
}

NULL_TOKENS = {
    "", "na", "n/a", "n.a.", "none", "nil", "null", "-", "--", "nan",
    "not applicable", "not available", "tbd", "tba", "unknown",
}
