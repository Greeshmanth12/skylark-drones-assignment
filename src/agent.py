"""
Conversational BI agent.

Architecture: the LLM (Claude) never computes numbers itself. It is given a
small set of read-only "tools" that wrap the deterministic functions in
bi_metrics.py / data_layer.py, plus a running data-quality report. Claude's
job is query understanding (map a founder's loose natural-language question
to the right tool + filters), asking a clarifying question when a request is
genuinely ambiguous (an unrecognized sector name, "this quarter" needing a
calendar anchor, a company alias shared by multiple clients), and
synthesizing tool results into a founder-readable answer with explicit
caveats pulled from the data-quality report.

This keeps every number traceable to a real pandas aggregation while still
giving a natural conversational interface. If ANTHROPIC_API_KEY is not set,
`RuleBasedAgent` provides a deterministic fallback covering the same tool
surface via keyword matching, so the prototype still functions for a
reviewer without API credentials configured.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

import bi_metrics as bm
from data_layer import (
    DataQualityReport, load_deals, load_work_orders,
    deal_name_ambiguity, lookup_deal_by_name, sector_aggregate_comparison,
)

MODEL = "claude-sonnet-4-6"


# --------------------------------------------------------------------------
# Data cache — load once per process, refreshable on demand
# --------------------------------------------------------------------------

@dataclass
class DataBundle:
    deals: pd.DataFrame
    deals_report: DataQualityReport
    work_orders: pd.DataFrame
    wo_report: DataQualityReport

    @property
    def known_sectors(self) -> list[str]:
        s = set(self.deals["sector"].dropna()) | set(self.work_orders["sector"].dropna())
        return sorted(s)


_cache: DataBundle | None = None


def get_data(refresh: bool = False) -> DataBundle:
    global _cache
    if _cache is None or refresh:
        deals, drep = load_deals()
        wo, wrep = load_work_orders()
        _cache = DataBundle(deals=deals, deals_report=drep, work_orders=wo, wo_report=wrep)
    return _cache


def _resolve_sector(data: DataBundle, sector: str | None) -> tuple[str | None, str | None]:
    """Fuzzy-resolve a user-provided sector string against known sector
    values. Returns (resolved_sector_or_None, clarification_message_or_None).
    Handles common founder phrasing ('energy sector' -> no exact match ->
    ask; 'mining' -> 'Mining')."""
    if not sector:
        return None, None
    known = data.known_sectors
    lower_map = {s.lower(): s for s in known}
    if sector.lower() in lower_map:
        return lower_map[sector.lower()], None
    # substring match
    hits = [s for s in known if sector.lower() in s.lower() or s.lower() in sector.lower()]
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return None, f"'{sector}' matches multiple sectors in the data: {', '.join(hits)}. Which did you mean?"
    return None, (
        f"I don't see a sector called '{sector}' in the data. Known sectors are: "
        f"{', '.join(known)}. Which one did you mean?"
    )


# --------------------------------------------------------------------------
# Tool implementations (thin wrappers returning JSON-safe dicts)
# --------------------------------------------------------------------------

def _jsonable(obj):
    if isinstance(obj, pd.DataFrame):
        return json.loads(obj.to_json(orient="records", date_format="iso"))
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, float) and pd.isna(obj):
        return None
    return obj


def tool_pipeline_summary(sector: str | None = None, year: int | None = None, quarter: int | None = None) -> dict:
    data = get_data()
    resolved, clarify = _resolve_sector(data, sector)
    if clarify:
        return {"needs_clarification": clarify}
    q = (year, quarter) if year and quarter else None
    return _jsonable(bm.pipeline_summary(data.deals, sector=resolved, quarter=q))


def tool_win_rate(sector: str | None = None) -> dict:
    data = get_data()
    resolved, clarify = _resolve_sector(data, sector)
    if clarify:
        return {"needs_clarification": clarify}
    return _jsonable(bm.win_rate(data.deals, sector=resolved))


def tool_revenue_summary(sector: str | None = None, year: int | None = None, quarter: int | None = None) -> dict:
    data = get_data()
    resolved, clarify = _resolve_sector(data, sector)
    if clarify:
        return {"needs_clarification": clarify}
    q = (year, quarter) if year and quarter else None
    return _jsonable(bm.revenue_summary(data.deals, sector=resolved, quarter=q))


def tool_sector_performance() -> dict:
    data = get_data()
    return {"rows": _jsonable(bm.sector_performance(data.deals))}


def tool_owner_performance() -> dict:
    data = get_data()
    return {"rows": _jsonable(bm.owner_performance(data.deals))}


def tool_stale_open_deals(staleness_days: int = 60) -> dict:
    data = get_data()
    df = bm.stale_open_deals(data.deals, staleness_days=staleness_days)
    return {"count": len(df), "rows": _jsonable(df.head(25))}


def tool_execution_status_breakdown(sector: str | None = None) -> dict:
    data = get_data()
    resolved, clarify = _resolve_sector(data, sector)
    if clarify:
        return {"needs_clarification": clarify}
    return {"rows": _jsonable(bm.execution_status_breakdown(data.work_orders, sector=resolved))}


def tool_billing_collections_summary(sector: str | None = None) -> dict:
    data = get_data()
    resolved, clarify = _resolve_sector(data, sector)
    if clarify:
        return {"needs_clarification": clarify}
    return _jsonable(bm.billing_collections_summary(data.work_orders, sector=resolved))


def tool_ar_priority_accounts() -> dict:
    data = get_data()
    df = bm.ar_priority_accounts(data.work_orders)
    return {"count": len(df), "rows": _jsonable(df.head(25))}


def tool_sector_ops_health() -> dict:
    data = get_data()
    return {"rows": _jsonable(bm.sector_ops_health(data.work_orders))}


def tool_sector_cross_board_comparison() -> dict:
    """Sector-level pipeline vs. delivery comparison. This is the
    recommended way to answer cross-board questions — see the note on why
    a row-level join between the two boards is unreliable."""
    data = get_data()
    return {
        "rows": _jsonable(sector_aggregate_comparison(data.deals, data.work_orders)),
        "note": (
            "Deals and Work Orders are compared at the sector level, not joined "
            "row-by-row. The masked 'deal name' aliases (e.g. 'Sakura') are reused "
            "across many distinct client companies in this dataset, so a name-based "
            "row join would incorrectly link unrelated companies for roughly 1 in "
            "4 names."
        ),
    }


def tool_lookup_company_by_alias(name: str) -> dict:
    data = get_data()
    result = lookup_deal_by_name(data.deals, name)
    out = {
        "query": name,
        "distinct_companies_sharing_this_name": result["distinct_companies_sharing_this_name"],
        "ambiguous": result["ambiguous"],
        "matches": _jsonable(result["matches"]),
    }
    if result["ambiguous"]:
        out["needs_clarification"] = (
            f"'{name}' is a masked alias shared by {result['distinct_companies_sharing_this_name']} "
            "different companies in the Deals board. Which Client Code did you mean? "
            f"Options: {', '.join(sorted(result['matches']['client_code'].dropna().unique()))}"
        )
    return out


def tool_data_quality_report() -> dict:
    data = get_data()
    return {
        "deals_board": {
            "rows_ingested": data.deals_report.rows_ingested,
            "junk_rows_dropped": data.deals_report.junk_rows_dropped,
            "duplicates_dropped": data.deals_report.exact_duplicates_dropped,
            "missing_value_field_pct": data.deals_report.missing_value_field_pct,
            "notes": data.deals_report.notes,
        },
        "work_orders_board": {
            "rows_ingested": data.wo_report.rows_ingested,
            "junk_rows_dropped": data.wo_report.junk_rows_dropped,
            "duplicates_dropped": data.wo_report.exact_duplicates_dropped,
            "missing_value_field_pct": data.wo_report.missing_value_field_pct,
            "notes": data.wo_report.notes,
        },
    }


def tool_list_known_sectors() -> dict:
    data = get_data()
    return {"sectors": data.known_sectors}


TOOL_IMPLS = {
    "pipeline_summary": tool_pipeline_summary,
    "win_rate": tool_win_rate,
    "revenue_summary": tool_revenue_summary,
    "sector_performance": tool_sector_performance,
    "owner_performance": tool_owner_performance,
    "stale_open_deals": tool_stale_open_deals,
    "execution_status_breakdown": tool_execution_status_breakdown,
    "billing_collections_summary": tool_billing_collections_summary,
    "ar_priority_accounts": tool_ar_priority_accounts,
    "sector_ops_health": tool_sector_ops_health,
    "sector_cross_board_comparison": tool_sector_cross_board_comparison,
    "lookup_company_by_alias": tool_lookup_company_by_alias,
    "data_quality_report": tool_data_quality_report,
    "list_known_sectors": tool_list_known_sectors,
}

TOOL_SPECS = [
    {
        "name": "pipeline_summary",
        "description": "Open sales pipeline: deal count, known + weighted value, breakdown by funnel stage. Optionally filter by sector and/or a specific quarter (by Tentative Close Date, since Actual Close Date is rarely populated).",
        "input_schema": {
            "type": "object",
            "properties": {
                "sector": {"type": "string", "description": "Sector/service name, e.g. 'Mining'. Omit for all sectors."},
                "year": {"type": "integer", "description": "Calendar year for quarter filter, e.g. 2026."},
                "quarter": {"type": "integer", "description": "Quarter number 1-4. Provide with year to filter by quarter."},
            },
        },
    },
    {
        "name": "win_rate",
        "description": "Win rate (Won / (Won+Dead)) over deals that have reached a terminal outcome. Excludes still-open and on-hold deals from the denominator on purpose.",
        "input_schema": {"type": "object", "properties": {"sector": {"type": "string"}}},
    },
    {
        "name": "revenue_summary",
        "description": "Closed-won revenue, with breakdown of which date field was used to place each deal in time (actual close date vs. tentative close date vs. created-date fallback).",
        "input_schema": {
            "type": "object",
            "properties": {
                "sector": {"type": "string"},
                "year": {"type": "integer"},
                "quarter": {"type": "integer"},
            },
        },
    },
    {
        "name": "sector_performance",
        "description": "Per-sector table: total/open/won/dead deal counts, won value, open value, win rate. Use for 'which sector is doing best' style questions.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "owner_performance",
        "description": "Per sales-owner table: deal counts by outcome and total won value. Use for 'how is [owner] doing' or leaderboard questions.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "stale_open_deals",
        "description": "Open deals that have sat without progressing for longer than a threshold (default 60 days since creation). Use for 'what's stuck in the pipeline' questions.",
        "input_schema": {"type": "object", "properties": {"staleness_days": {"type": "integer"}}},
    },
    {
        "name": "execution_status_breakdown",
        "description": "Work-order execution status counts and contract value (Completed/Ongoing/Not Started/Paused-Stuck/etc), optionally filtered by sector.",
        "input_schema": {"type": "object", "properties": {"sector": {"type": "string"}}},
    },
    {
        "name": "billing_collections_summary",
        "description": "Contract value, billed value, collected value, and outstanding receivables across work orders, optionally filtered by sector. Use for revenue-collection / cash-health questions.",
        "input_schema": {"type": "object", "properties": {"sector": {"type": "string"}}},
    },
    {
        "name": "ar_priority_accounts",
        "description": "Work orders flagged as AR priority accounts, sorted by amount receivable descending. Use for 'who owes us the most' / collections-risk questions.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "sector_ops_health",
        "description": "Per-sector operational table: work order counts, completed/ongoing/stuck counts, contract value, collection rate.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "sector_cross_board_comparison",
        "description": "Combines the Deals board (pipeline/won) and Work Orders board (delivery/billing) at the sector level — this is the correct way to answer any question spanning both boards, since individual deals cannot be reliably matched to individual work orders in this data (see the tool's returned note).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "lookup_company_by_alias",
        "description": "Look up a specific named deal/company (the masked alias used in the Deals board, e.g. 'Sakura'). Always check the 'ambiguous' flag in the result — many aliases are reused across multiple distinct companies, and an ambiguous result should be surfaced to the user rather than answered as if it were one company.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    },
    {
        "name": "data_quality_report",
        "description": "Structural data-quality summary for both boards: rows dropped as junk/duplicates, % missing per key field, and notes. Call this if the user asks about data quality directly, or when you want to ground a caveat in a specific number rather than a vague disclaimer.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_known_sectors",
        "description": "The exact set of sector values present in the data. Call this before guessing a sector spelling, or when a sector filter returned a 'needs_clarification' result.",
        "input_schema": {"type": "object", "properties": {}},
    },
]


SYSTEM_PROMPT = """You are Skylark Drones' internal Business Intelligence agent for \
founders and executives. You answer questions about the Deals (sales pipeline) and \
Work Orders (project execution/billing) boards.

Rules:
1. Never compute or guess a number yourself. Always call a tool and report only what \
it returns. If no tool covers the question, say so plainly rather than estimating.
2. If a tool result contains "needs_clarification", stop and ask the user that \
question directly instead of guessing which sector/company they meant.
3. Every answer involving totals, revenue, or pipeline value must mention any material \
caveat from the tool result (missing-value counts, date-field fallbacks used, small \
sample sizes) in plain language — a founder should know how much to trust the number, \
not just see it.
4. For any question spanning both boards (pipeline vs delivery, sales vs billing), use \
sector_cross_board_comparison rather than trying to match individual deals to individual \
work orders — a row-level match is not reliable in this data (masked name aliases are \
reused across unrelated companies).
5. If the user's question is ambiguous (vague time range, no sector specified where it \
would change the answer materially, an unrecognized term), ask ONE concise clarifying \
question rather than assuming.
6. Keep answers tight and founder-readable: lead with the number/insight, then one or two \
sentences of context, then caveats if material. Avoid re-stating raw JSON.
7. All monetary values in the data are in Indian Rupees (₹); format large sums with \
Lakh/Crore or comma grouping as appropriate, and always state the currency.
8. If asked to "prepare a leadership update" or similar, pull the sector_performance, \
sector_ops_health, and data_quality_report tools (and others as relevant) and produce a \
structured summary: headline metrics, notable risks (stale deals, low collection rate, \
AR priority accounts), and data caveats — formatted for someone to paste into a deck or \
email, not a raw data dump.
"""


# --------------------------------------------------------------------------
# Claude-backed agent
# --------------------------------------------------------------------------

class ClaudeAgent:
    def __init__(self, api_key: str | None = None):
        import anthropic  # deferred import so the module loads without the package installed
        self.client = anthropic.Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))

    def chat(self, message: str, history: list[dict] | None = None) -> tuple[str, list[dict]]:
        history = list(history or [])
        history.append({"role": "user", "content": message})

        for _ in range(6):  # bounded tool-call loop
            resp = self.client.messages.create(
                model=MODEL,
                max_tokens=1500,
                system=SYSTEM_PROMPT,
                tools=TOOL_SPECS,
                messages=history,
            )
            history.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason != "tool_use":
                final_text = "".join(b.text for b in resp.content if b.type == "text")
                return final_text, history

            tool_results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                impl = TOOL_IMPLS.get(block.name)
                try:
                    result = impl(**block.input) if impl else {"error": f"unknown tool {block.name}"}
                except Exception as e:  # noqa: BLE001
                    result = {"error": str(e)}
                tool_results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result, default=str)}
                )
            history.append({"role": "user", "content": tool_results})

        return "I wasn't able to settle on an answer within my tool-call budget — could you narrow the question?", history


# --------------------------------------------------------------------------
# Rule-based fallback (no ANTHROPIC_API_KEY needed)
# --------------------------------------------------------------------------

_SECTOR_HINT_RE = re.compile(
    r"\b(mining|renewables?|railways?|powerline|construction|dsp|tender|manufacturing|"
    r"security|aviation|energy)\b", re.IGNORECASE
)

def _extract_sector(text: str) -> str | None:
    m = _SECTOR_HINT_RE.search(text)
    if not m:
        return None
    word = m.group(1).lower()
    aliases = {"energy": "Renewables"}  # founders often say "energy" loosely; ask instead of assume
    return aliases.get(word, word.title())


class RuleBasedAgent:
    """Deterministic keyword-routed fallback used when no Anthropic API key
    is configured. Covers the same tool surface with simpler, non-LLM query
    understanding — good enough for a working demo, not a substitute for
    the Claude-backed agent's flexible phrasing support."""

    def chat(self, message: str, history: list[dict] | None = None) -> tuple[str, list[dict]]:
        text = message.lower()
        data = get_data()

        # ambiguous "energy sector" style phrasing -> clarify rather than assume
        if "energy" in text and "sector" in text:
            return (
                "By 'energy sector' do you mean Renewables, Powerline, or both? "
                f"Known sectors in the data: {', '.join(data.known_sectors)}.",
                history or [],
            )

        sector = _extract_sector(message)

        if any(k in text for k in ["leadership update", "leadership summary", "board update", "exec summary"]):
            return self._leadership_update(), history or []

        if "data quality" in text or "data issues" in text or "caveat" in text:
            r = tool_data_quality_report()
            return self._format_dq(r), history or []

        if "stale" in text or "stuck" in text:
            r = tool_stale_open_deals()
            return f"{r['count']} open deals have sat for 60+ days without progressing. Top ones:\n" + \
                   "\n".join(f"- {row['deal_name']} ({row['sector']}, created {row['created_date']})" for row in r["rows"][:8]), history or []

        if "win rate" in text or "won vs" in text or "conversion" in text:
            r = tool_win_rate(sector)
            if r.get("needs_clarification"):
                return r["needs_clarification"], history or []
            return (
                f"Win rate for {r['scope']}: {r['win_rate_pct']}% ({r['won']} won / {r['total_decided']} decided). "
                f"Excludes {r['excluded_open']} still-open and {r['excluded_on_hold']} on-hold deals.",
                history or [],
            )

        if "revenue" in text:
            r = tool_revenue_summary(sector)
            if r.get("needs_clarification"):
                return r["needs_clarification"], history or []
            return (
                f"Closed-won revenue for {r['scope']}: ₹{r['revenue_known']:,.0f} across "
                f"{r['deals_with_value_count']} deals with a recorded value "
                f"({r['deals_missing_value_count']} won deals have no value on file and are excluded).",
                history or [],
            )

        if "collection" in text or "billing" in text or "receivable" in text or "ar " in text:
            r = tool_billing_collections_summary(sector)
            if r.get("needs_clarification"):
                return r["needs_clarification"], history or []
            return (
                f"For {r['scope']}: contract value ₹{r['total_contract_value_incl_gst']:,.0f}, "
                f"billed ₹{r['total_billed_incl_gst']:,.0f}, collected ₹{r['total_collected_incl_gst']:,.0f}, "
                f"outstanding receivable ₹{r['receivable_as_reported']:,.0f}.",
                history or [],
            )

        if "pipeline" in text:
            r = tool_pipeline_summary(sector)
            if r.get("needs_clarification"):
                return r["needs_clarification"], history or []
            return (
                f"Open pipeline for {r['scope']}: {r['deal_count']} deals, known value ₹{r['known_value_sum']:,.0f} "
                f"({r['deals_with_value_count']} of {r['deal_count']} have a recorded value), "
                f"probability-weighted estimate ≈ ₹{r['weighted_value_estimate']:,.0f}.",
                history or [],
            )

        if "sector" in text and ("perform" in text or "compare" in text or "which" in text):
            rows = tool_sector_performance()["rows"]
            top = sorted(rows, key=lambda r: r.get("won_value") or 0, reverse=True)[:5]
            lines = [f"- {r['sector']}: ₹{r['won_value']:,.0f} won ({r['won_deals']} deals), win rate {r.get('win_rate_pct')}%" for r in top]
            return "Top sectors by won value:\n" + "\n".join(lines), history or []

        return (
            "I can answer questions about pipeline, revenue, win rate, sector/owner "
            "performance, execution status, billing & collections, AR priority accounts, "
            "or prepare a leadership update. Try rephrasing with one of those terms, or "
            "set ANTHROPIC_API_KEY for full free-form conversational understanding.",
            history or [],
        )

    def _format_dq(self, r: dict) -> str:
        lines = ["**Data quality snapshot**"]
        for board, key in [("Deals", "deals_board"), ("Work Orders", "work_orders_board")]:
            b = r[key]
            lines.append(
                f"- {board}: {b['rows_ingested']} rows ingested, {b['junk_rows_dropped']} junk rows "
                f"and {b['duplicates_dropped']} exact duplicates dropped."
            )
            for note in b["notes"]:
                lines.append(f"    - {note}")
        return "\n".join(lines)

    def _leadership_update(self) -> str:
        return build_leadership_update_text()


def get_agent():
    """Returns the Claude-backed agent if an API key is available and the
    anthropic package is importable; otherwise the rule-based fallback."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return ClaudeAgent()
        except Exception:
            pass
    return RuleBasedAgent()


# --------------------------------------------------------------------------
# Leadership update (see leadership_update.py for the richer formatted version)
# --------------------------------------------------------------------------

def build_leadership_update_text() -> str:
    from leadership_update import generate_leadership_update
    return generate_leadership_update(get_data())
