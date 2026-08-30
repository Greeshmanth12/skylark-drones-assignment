"""
Data resilience layer.

Monday.com boards populated by humans (or bulk CSV import) accumulate the
usual mess: re-pasted header rows, blank-vs-"N/A"-vs-"-" nulls, dates as
strings in three different formats, inconsistent casing on categorical
fields, stray whitespace, exact duplicate rows from double-imports, and
columns that are simply never used. This module turns raw rows (whether
pulled live from the monday.com API or read from a board export) into a
clean, typed, canonical DataFrame plus a per-row list of data-quality flags
that the agent can surface to the user instead of silently guessing.

Design principle: never invent a value. Where data is missing or
unparseable, we record `None` and a flag — we do not impute a mean, assume
a default sector, or drop the row unless it is a clear junk/duplicate row.
Silent imputation is what causes wrong founder-facing numbers.
"""

from __future__ import annotations

import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any

import pandas as pd

from board_schema import NULL_TOKENS


# --------------------------------------------------------------------------
# Column mapping
# --------------------------------------------------------------------------

def _norm_title(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower())


def map_columns(columns: list[str], alias_map: dict[str, list[str]]) -> tuple[dict[str, str], list[str]]:
    """
    Map raw column titles -> canonical field names using the alias config.
    Returns (mapping raw_col -> canonical_field, list of unmapped raw columns).

    Matching order: exact normalized match, then substring match (either
    direction), then fuzzy similarity (ratio > 0.85) as a last resort. This
    means "Deal Status" and "Deal  status" and "status" all resolve, but
    something genuinely unrecognized is reported rather than guessed.
    """
    normalized_lookup: dict[str, str] = {}
    for canonical, aliases in alias_map.items():
        for alias in aliases:
            normalized_lookup[_norm_title(alias)] = canonical

    mapping: dict[str, str] = {}
    unmapped: list[str] = []
    used_canonicals: set[str] = set()

    for col in columns:
        n = _norm_title(col)
        if not n:
            continue
        # exact
        if n in normalized_lookup:
            canon = normalized_lookup[n]
            if canon not in used_canonicals:
                mapping[col] = canon
                used_canonicals.add(canon)
                continue
        # substring
        hit = None
        for alias_n, canon in normalized_lookup.items():
            if canon in used_canonicals:
                continue
            if alias_n in n or n in alias_n:
                hit = canon
                break
        if hit:
            mapping[col] = hit
            used_canonicals.add(hit)
            continue
        # fuzzy
        best_canon, best_score = None, 0.0
        for alias_n, canon in normalized_lookup.items():
            if canon in used_canonicals:
                continue
            score = SequenceMatcher(None, n, alias_n).ratio()
            if score > best_score:
                best_score, best_canon = score, canon
        if best_canon and best_score > 0.85:
            mapping[col] = best_canon
            used_canonicals.add(best_canon)
        else:
            unmapped.append(col)

    return mapping, unmapped


# --------------------------------------------------------------------------
# Value-level normalization
# --------------------------------------------------------------------------

def clean_text(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    s = re.sub(r"\s+", " ", s)
    if s.lower() in NULL_TOKENS:
        return None
    return s


def clean_number(val: Any) -> float | None:
    """Strip currency symbols/commas/whitespace; treat null tokens and
    negative-looking placeholder text as missing rather than crashing."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if pd.isna(val):
            return None
        return float(val)
    s = str(val).strip()
    if s.lower() in NULL_TOKENS:
        return None
    s = re.sub(r"[₹$,\s]", "", s)
    s = s.replace("(", "-").replace(")", "")  # accounting negatives
    if s in ("", "-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_DATE_FORMATS = [
    "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d-%b-%Y",
    "%b %d, %Y", "%d.%m.%Y", "%Y/%m/%d",
]


def clean_date(val: Any) -> pd.Timestamp | None:
    """Parse dates from a live Excel/monday datetime, ISO string, or one of
    several human-entered formats. Ambiguous d/m vs m/d strings are resolved
    day-first (this dataset is India-based), but we sanity check the result
    isn't absurd (e.g. year < 2015 or > 2035) before trusting it."""
    if val is None:
        return None
    if isinstance(val, pd.Timestamp):
        ts = val
    elif isinstance(val, datetime):
        ts = pd.Timestamp(val)
    else:
        s = str(val).strip()
        if not s or s.lower() in NULL_TOKENS:
            return None
        ts = None
        for fmt in _DATE_FORMATS:
            try:
                ts = pd.Timestamp(datetime.strptime(s, fmt))
                break
            except ValueError:
                continue
        if ts is None:
            try:
                ts = pd.Timestamp(pd.to_datetime(s, dayfirst=True, errors="raise"))
            except Exception:
                return None
    if pd.isna(ts):
        return None
    if ts.year < 2015 or ts.year > 2035:
        return None
    return ts


def canonicalize_category(val: Any, lookup: dict[str, str]) -> str | None:
    text = clean_text(val)
    if text is None:
        return None
    hit = lookup.get(text.lower())
    return hit if hit else text  # unknown categories are preserved verbatim, not dropped


def parse_multi_value(val: Any, sep_pattern: str = r"[+,/]") -> list[str]:
    """'Service + Spectra' -> ['Service', 'Spectra']; robust to missing."""
    text = clean_text(val)
    if text is None:
        return []
    parts = [p.strip() for p in re.split(sep_pattern, text) if p.strip()]
    return parts


# --------------------------------------------------------------------------
# Row-level junk detection
# --------------------------------------------------------------------------

def is_junk_header_row(row: pd.Series, raw_columns: list[str]) -> bool:
    """Detects a repeated/re-pasted header row embedded mid-table — the
    classic 'someone re-imported a CSV with headers into the middle of the
    board' artifact. True when >= 2 cell values equal their own column's
    header text."""
    hits = 0
    for col in raw_columns:
        v = row.get(col)
        if v is not None and str(v).strip().lower() == str(col).strip().lower():
            hits += 1
    return hits >= 2


def strip_junk_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    cols = list(df.columns)
    mask = df.apply(lambda r: is_junk_header_row(r, cols), axis=1)
    return df.loc[~mask].copy(), int(mask.sum())


def drop_exact_duplicates(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Drop rows that are identical across every hashable (non-list) column.
    List-typed columns (e.g. parsed multi-select fields) are excluded from
    the comparison since they can't be hashed, not skipped entirely."""
    before = len(df)
    hashable_cols = [c for c in df.columns if not df[c].map(lambda v: isinstance(v, list)).any()]
    out = df.drop_duplicates(subset=hashable_cols, keep="first")
    return out, before - len(out)
