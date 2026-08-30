"""
Read-only monday.com API client.

Uses the GraphQL v2 API (https://api.monday.com/v2). Deliberately exposes
only read operations (`boards`, `items_page`, `column_values`) — the
assignment scopes this integration as read-only, and not shipping a mutation
surface removes an entire class of "the agent accidentally edited a founder's
board" risk.

Handles:
- Pagination via `items_page` cursors (boards here are small, but this holds
  for boards with tens of thousands of items).
- Complexity-based rate limiting: monday.com budgets queries by "complexity
  points" per minute; a 429/complexity error triggers exponential backoff
  and retry rather than surfacing a raw HTTP error to the founder.
- Auth failures (bad/expired token) surfaced as a clear, actionable error
  rather than a stack trace.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import requests

MONDAY_API_URL = "https://api.monday.com/v2"


class MondayAuthError(RuntimeError):
    pass


class MondayAPIError(RuntimeError):
    pass


@dataclass
class MondayItem:
    id: str
    name: str
    # raw column title -> string value, as returned by the API's text-value field
    columns: dict[str, str] = field(default_factory=dict)


class MondayClient:
    def __init__(self, api_token: str | None = None, timeout: int = 30):
        self.api_token = api_token or os.environ.get("MONDAY_API_TOKEN")
        if not self.api_token:
            raise MondayAuthError(
                "No monday.com API token found. Set MONDAY_API_TOKEN as an "
                "environment variable, or generate one under monday.com > "
                "Admin > API. The agent cannot read board data without it."
            )
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {"Authorization": self.api_token, "Content-Type": "application/json"}
        )

    # -- low level -------------------------------------------------------

    def _post(self, query: str, variables: dict | None = None, max_retries: int = 4) -> dict:
        payload = {"query": query, "variables": variables or {}}
        backoff = 1.5
        last_err: Exception | None = None

        for attempt in range(max_retries):
            try:
                resp = self._session.post(MONDAY_API_URL, json=payload, timeout=self.timeout)
            except requests.RequestException as e:
                last_err = e
                time.sleep(backoff ** attempt)
                continue

            if resp.status_code == 401:
                raise MondayAuthError(
                    "monday.com rejected the API token (401). It may be "
                    "expired or scoped without board-read permission."
                )

            if resp.status_code == 429:
                # Complexity/rate limit — respect Retry-After when present.
                wait = float(resp.headers.get("Retry-After", backoff ** attempt))
                time.sleep(wait)
                continue

            try:
                data = resp.json()
            except ValueError:
                last_err = MondayAPIError(f"Non-JSON response (HTTP {resp.status_code})")
                time.sleep(backoff ** attempt)
                continue

            if "errors" in data:
                messages = "; ".join(e.get("message", str(e)) for e in data["errors"])
                # Complexity budget errors are retryable; everything else isn't.
                if "complexity" in messages.lower() or "rate limit" in messages.lower():
                    last_err = MondayAPIError(messages)
                    time.sleep(backoff ** attempt)
                    continue
                raise MondayAPIError(f"monday.com API error: {messages}")

            return data.get("data", {})

        raise MondayAPIError(f"monday.com API unavailable after {max_retries} retries: {last_err}")

    # -- public API --------------------------------------------------------

    def list_boards(self) -> list[dict[str, str]]:
        query = """
        query { boards (limit: 100) { id name description } }
        """
        data = self._post(query)
        return data.get("boards", [])

    def find_board_id(self, name_contains: str) -> str | None:
        for b in self.list_boards():
            if name_contains.lower() in b["name"].lower():
                return b["id"]
        return None

    def get_board_columns(self, board_id: str) -> list[dict[str, str]]:
        query = """
        query ($boardId: [ID!]) {
          boards (ids: $boardId) { columns { id title type } }
        }
        """
        data = self._post(query, {"boardId": [board_id]})
        boards = data.get("boards", [])
        return boards[0]["columns"] if boards else []

    def get_all_items(self, board_id: str, page_size: int = 100) -> list[MondayItem]:
        """Fetch every item on a board with its column values, following
        the items_page cursor until exhausted."""
        columns = self.get_board_columns(board_id)
        col_id_to_title = {c["id"]: c["title"] for c in columns}

        query = """
        query ($boardId: ID!, $cursor: String, $limit: Int!) {
          boards (ids: [$boardId]) {
            items_page (limit: $limit, cursor: $cursor) {
              cursor
              items {
                id
                name
                column_values { id text value }
              }
            }
          }
        }
        """
        items: list[MondayItem] = []
        cursor = None
        while True:
            data = self._post(
                query, {"boardId": board_id, "cursor": cursor, "limit": page_size}
            )
            boards = data.get("boards", [])
            if not boards:
                break
            page = boards[0]["items_page"]
            for raw in page["items"]:
                cols = {}
                for cv in raw["column_values"]:
                    title = col_id_to_title.get(cv["id"], cv["id"])
                    cols[title] = cv.get("text")
                items.append(MondayItem(id=raw["id"], name=raw["name"], columns=cols))
            cursor = page.get("cursor")
            if not cursor:
                break
        return items

    def items_to_rows(self, items: list[MondayItem], name_field_title: str) -> list[dict[str, Any]]:
        """Flatten MondayItem list into row dicts keyed by column title,
        with the item's `name` column injected under `name_field_title` so
        downstream mapping (which expects e.g. 'Deal Name' as a column) works
        uniformly whether the value lives in monday's dedicated name field
        or in a regular column."""
        rows = []
        for it in items:
            row = dict(it.columns)
            row.setdefault(name_field_title, it.name)
            rows.append(row)
        return rows
