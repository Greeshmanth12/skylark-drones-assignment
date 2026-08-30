import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from data_cleaning import (  # noqa: E402
    clean_date, clean_number, clean_text, drop_exact_duplicates,
    is_junk_header_row, map_columns, parse_multi_value, strip_junk_rows,
)


def test_clean_text_null_tokens():
    for tok in ["", "N/A", "n/a", "-", "--", "None", "  ", "TBD"]:
        assert clean_text(tok) is None
    assert clean_text("  Mining  ") == "Mining"


def test_clean_number_handles_currency_and_commas():
    assert clean_number("₹1,20,000") == 120000.0
    assert clean_number("$1,000.50") == 1000.50
    assert clean_number("(500)") == -500.0
    assert clean_number("N/A") is None
    assert clean_number(None) is None
    assert clean_number(1500.5) == 1500.5


def test_clean_date_multiple_formats():
    assert clean_date("2026-02-26") == pd.Timestamp("2026-02-26")
    assert clean_date("26/02/2026") == pd.Timestamp("2026-02-26")
    assert clean_date("26-Feb-2026") == pd.Timestamp("2026-02-26")
    assert clean_date("N/A") is None
    assert clean_date("") is None
    assert clean_date(None) is None


def test_clean_date_rejects_absurd_years():
    assert clean_date("2099-01-01") is None
    assert clean_date("1990-01-01") is None


def test_parse_multi_value():
    assert parse_multi_value("Service + Spectra") == ["Service", "Spectra"]
    assert parse_multi_value("Dock + DMO + Spectra + Service") == ["Dock", "DMO", "Spectra", "Service"]
    assert parse_multi_value(None) == []
    assert parse_multi_value("Hardware") == ["Hardware"]


def test_is_junk_header_row_detects_repeated_header():
    cols = ["Deal Name", "Deal Status", "Sector/service"]
    junk_row = pd.Series({"Deal Name": "Deal Name", "Deal Status": "Deal Status", "Sector/service": "Sector/service"})
    real_row = pd.Series({"Deal Name": "Naruto", "Deal Status": "Open", "Sector/service": "Mining"})
    assert is_junk_header_row(junk_row, cols) is True
    assert is_junk_header_row(real_row, cols) is False


def test_strip_junk_rows_end_to_end():
    df = pd.DataFrame([
        {"Deal Name": "Naruto", "Deal Status": "Open"},
        {"Deal Name": "Deal Name", "Deal Status": "Deal Status"},  # junk
        {"Deal Name": "Sasuke", "Deal Status": "Won"},
    ])
    clean, n = strip_junk_rows(df)
    assert n == 1
    assert len(clean) == 2
    assert "Deal Name" not in clean["Deal Name"].values


def test_drop_exact_duplicates_ignores_unhashable_columns():
    df = pd.DataFrame([
        {"a": 1, "b": "x", "tags": ["p", "q"]},
        {"a": 1, "b": "x", "tags": ["p", "q"]},  # exact dup (tags differ by identity but equal by value)
        {"a": 2, "b": "y", "tags": ["r"]},
    ])
    out, n = drop_exact_duplicates(df)
    assert n == 1
    assert len(out) == 2


def test_map_columns_handles_reordering_and_case():
    raw_cols = ["  deal status ", "Deal Name", "SECTOR/SERVICE", "Something Unrecognized"]
    alias_map = {
        "deal_status": ["deal status", "status"],
        "deal_name": ["deal name", "name"],
        "sector": ["sector/service", "sector"],
    }
    mapping, unmapped = map_columns(raw_cols, alias_map)
    assert mapping["  deal status "] == "deal_status"
    assert mapping["Deal Name"] == "deal_name"
    assert mapping["SECTOR/SERVICE"] == "sector"
    assert "Something Unrecognized" in unmapped


def test_map_columns_does_not_double_assign_same_canonical():
    # Two raw columns that could both fuzzily match "status" should not both
    # collapse onto deal_status — the second should be reported unmapped
    # rather than silently overwriting the first's data.
    raw_cols = ["Deal Status", "Collection status"]
    alias_map = {"deal_status": ["deal status", "status"]}
    mapping, unmapped = map_columns(raw_cols, alias_map)
    assert list(mapping.values()).count("deal_status") == 1
