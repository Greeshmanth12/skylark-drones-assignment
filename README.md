# skylark-drones-assignment

#  Business Intelligence Agent

A conversational agent that answers founder-level BI questions by reading the **Deals**
(sales pipeline) and **Work Orders** (execution/billing) boards from monday.com — live via
the API, read-only.

## Quick start (demo mode — no monday.com account needed)

```bash
pip install -r requirements.txt
streamlit run app.py
```

With no environment variables set, the app reads the same-shaped data from local files in
`data/` instead of monday.com, so the whole thing is testable immediately. The sidebar always
shows which mode is active.

## Connecting to monday.com

1. Import `data/Deal_funnel_Data.xlsx` and `data/Work_Order_Tracker_Data.xlsx` into monday.com
   as two separate boards (any column types/layout — the agent maps columns by **title**, not
   position, so board structure is flexible; see `src/board_schema.py`).
2. monday.com → Avatar → Admin → API → generate a personal token (read access to boards is
   enough).
3. Set `MONDAY_API_TOKEN` (see `.env.example`). Restart the app — it will pull live data on
   the next query. A "🔄 Refresh data from source" button in the sidebar re-pulls without a
   restart.

## Connecting Claude (optional but recommended)

Set `ANTHROPIC_API_KEY` to enable free-form conversational query understanding (Claude decides
which BI function to call and phrases the answer). Without it, the app runs a simpler rule-based
query router covering the same functions via keyword matching — the prototype still works, just
with less flexible phrasing support.

## Architecture

```
monday.com API  ──┐
                   ├─> data_layer.py ──> data_cleaning.py ──> canonical DataFrames
local demo files ──┘        (column mapping,   (parsing, null handling,      (deals_df,
   (fallback)                 via board_schema)  junk-row/dup detection)      work_orders_df)
                                                                                    │
                                                                                    v
                                                                            bi_metrics.py
                                                                    (deterministic pandas aggregations:
                                                                     pipeline, revenue, win rate, sector/
                                                                     owner performance, ops, billing)
                                                                                    │
                                                              ┌─────────────────────┴─────────────────────┐
                                                              v                                             v
                                                        agent.py                              leadership_update.py
                                                (Claude tool-calling loop, or                (templated brief: headline
                                                 rule-based fallback — LLM never              metrics + risk flags +
                                                 computes numbers, only picks tools            data caveats)
                                                 and phrases the answer)
                                                              │
                                                              v
                                                          app.py (Streamlit chat UI)
```

**Key design decision — the LLM never does arithmetic.** Every number the agent reports comes
from a plain pandas function in `bi_metrics.py`. Claude's job is: map the founder's question to
the right function + filters, ask a clarifying question when the request is ambiguous, and
phrase the result with the caveats the tool result already carries. This means every number in a
chat answer is traceable back to a real aggregation over real rows — the LLM can misroute a
question, but it can't hallucinate a revenue figure.

**Same code path for live and demo data.** `data_layer.py` calls either the monday.com client or
a local file loader, but every line downstream (cleaning, mapping, BI functions, agent) is
identical either way. The CSV/XLSX files under `data/` exist only as the demo-mode data source,
not as a shortcut around monday.com when it's configured.

**Column mapping by title, not position/ID.** monday.com assigns opaque column IDs at board
creation and lets users reorder/rename columns. `board_schema.py` maps column *titles*
(case/whitespace-tolerant, with fuzzy fallback) to canonical field names, so the agent survives
a board being reconstructed with fresh column IDs or columns being reordered.

## What the data-resilience layer actually handles

Found and handled in the real sample data (not hypothetical):

- **Embedded junk header rows** — the Deal Tracker has rows where every cell equals its own
  column's header (a re-pasted CSV header mid-table). Detected structurally and dropped.
- **Header offset** — the Work Order Tracker's real header row is row 2, not row 1 (row 1 is
  blank). Handled at load time.
- **Inconsistent date formats and null tokens** — `clean_date`/`clean_number`/`clean_text`
  handle multiple date formats, currency symbols, accounting-style negatives, and the usual
  zoo of null spellings (`N/A`, `-`, `TBD`, blank, etc.) without raising.
- **Exact duplicate rows** — 12 fully-duplicated rows in the Deal Tracker are dropped; rows that
  merely *look* similar (e.g. the same deal re-listed at each pipeline stage with a different
  Tentative Close Date) are correctly kept, since collapsing those would delete real pipeline
  history.
- **Reused masked identity aliases** — the anonymized "Deal Name" (e.g. "Sakura") is reused
  across **21 different companies** in the Deals board alone, and Deals/Work Orders use
  unrelated code namespaces (`COMPANY###` vs `WOCOMPANY_###`). A naive row-level join between
  the two boards would silently cross-link unrelated companies on ~1 in 4 names. The agent
  does **not** offer a row-level join by default — cross-board questions are answered by
  aggregating each board by sector and comparing, and a name lookup explicitly flags ambiguity
  when it exists (see `data_layer.deal_name_ambiguity` / `lookup_deal_by_name`).
- **Mostly-empty fields treated as "not adopted" vs. "missing per row"** — several Work Order
  columns (Expected Billing Month, Collection Status, Collection Date, Actual Collection Month)
  are 100% blank. These are reported once as a board-level note rather than flagged on every
  single row, which would drown out more meaningful row-level gaps.
- **Sparse `Close Date (Actual)`** — populated on very few rows, including most "Won" deals.
  Revenue-by-quarter falls back to Tentative Close Date, then Created Date, and reports exactly
  how many rows used each fallback rather than silently blending them.

Run `pytest tests/` to see these covered as unit tests against synthetic edge cases matching
what's actually in the data.

## Deploying

Any host that runs a Streamlit app works. Fastest path: push this repo to GitHub, deploy on
[Streamlit Community Cloud](https://streamlit.io/cloud) (free), and set `MONDAY_API_TOKEN` /
`ANTHROPIC_API_KEY` as app secrets. No local setup required for a reviewer to test it once
deployed.

## Repo layout

```
app.py                     Streamlit chat UI
src/
  board_schema.py          Column-title alias maps + category canonicalization tables
  data_cleaning.py         Generic cleaning/normalization primitives (reusable, unit tested)
  monday_client.py         Read-only monday.com GraphQL client (pagination, retries, auth errors)
  data_layer.py            Loads + cleans both boards; demo/live source switch; cross-board logic
  bi_metrics.py            Deterministic BI aggregation functions (the only place numbers are computed)
  agent.py                 Claude tool-calling loop + rule-based fallback
  leadership_update.py     Templated leadership brief generator
data/                      Demo-mode data source (also the files to import into monday.com)
tests/                     pytest unit tests for the cleaning layer
```
