import html
from datetime import UTC, datetime
from typing import Any

import httpx


async def get_json_or_none(client: httpx.AsyncClient, url: str) -> Any | None:
    """GET JSON; a 404 means the board does not exist, any other HTTP error raises."""
    response = await client.get(url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def from_millis(value: int | float | None) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, UTC) if value else None


def unescape_html(value: str | None) -> str:
    return html.unescape(value or "")
