"""Company-tagged LeetCode problems from two public GitHub datasets.

Only metadata (title, link, difficulty, frequency, topics) is kept; problem statements stay on LeetCode.
"""

import csv
import io
import re
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from roleradar.config import get_settings

TOP_N = 25
DATASET_CREDITS = {
    "liquidslr": "https://github.com/liquidslr/leetcode-company-wise-problems",
    "snehasishroy": "https://github.com/snehasishroy/leetcode-companywise-interview-questions",
}
# Folder names the datasets use that cannot be derived from the company name.
ALIASES = {
    "hudson river trading": ("hrt",),
    "hrt": ("Hudson River Trading",),
}
_SUFFIX = re.compile(r"[,\s]+(inc|llc|ltd|corp|corporation|co)\.?$", re.IGNORECASE)


def name_candidates(company_name: str) -> list[str]:
    name = re.sub(r"\s*\(.*?\)\s*", " ", company_name).strip()
    names = [name, _SUFFIX.sub("", name).strip()]
    for candidate in list(names):
        names.extend(ALIASES.get(candidate.lower(), ()))
    return list(dict.fromkeys(n for n in names if n))


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _number(value: str | None) -> float:
    try:
        return float((value or "").strip().rstrip("%") or 0)
    except ValueError:
        return 0.0


def _problem_key(url: str) -> str:
    match = re.search(r"/problems/([^/?#]+)", urlsplit(url.strip()).path)
    return match.group(1).lower() if match else url.strip().lower()


async def _first_csv(client: httpx.AsyncClient, urls: list[str]) -> list[dict[str, str]]:
    for url in urls:
        resp = await client.get(url)
        if resp.status_code == 404:
            continue
        resp.raise_for_status()
        return list(csv.DictReader(io.StringIO(resp.text)))
    return []


def _merge(rows: list[dict[str, Any]], into: dict[str, dict[str, Any]]) -> None:
    for row in rows:
        if not row["url"] or not row["title"]:
            continue
        key = _problem_key(row["url"])
        existing = into.get(key)
        if existing is None:
            into[key] = row
            continue
        existing["frequency"] = max(existing["frequency"], row["frequency"])
        existing["topics"] = existing["topics"] or row["topics"]
        existing["sources"] = sorted(set(existing["sources"]) | set(row["sources"]))


async def company_problems(client: httpx.AsyncClient, company_name: str) -> list[dict[str, Any]]:
    settings = get_settings()
    names = name_candidates(company_name)
    liquidslr = await _first_csv(
        client, [f"{settings.leetcode_liquidslr_base}/{quote(n)}/{quote('5. All.csv')}" for n in names]
    )
    snehasishroy = await _first_csv(
        client,
        [
            f"{settings.leetcode_snehasishroy_base}/{slug}/all.csv"
            for slug in dict.fromkeys(slugify(n) for n in names)
        ],
    )
    merged: dict[str, dict[str, Any]] = {}
    _merge(
        [
            {
                "title": (r.get("Title") or "").strip(),
                "url": (r.get("Link") or "").strip(),
                "difficulty": (r.get("Difficulty") or "").strip().title(),
                "frequency": _number(r.get("Frequency")),
                "topics": [t.strip() for t in (r.get("Topics") or "").split(",") if t.strip()],
                "sources": ["liquidslr"],
            }
            for r in liquidslr
        ],
        merged,
    )
    _merge(
        [
            {
                "title": (r.get("Title") or "").strip(),
                "url": (r.get("URL") or "").strip(),
                "difficulty": (r.get("Difficulty") or "").strip().title(),
                "frequency": _number(r.get("Frequency %")),
                "topics": [],
                "sources": ["snehasishroy"],
            }
            for r in snehasishroy
        ],
        merged,
    )
    return sorted(merged.values(), key=lambda p: (-p["frequency"], p["title"]))[:TOP_N]
