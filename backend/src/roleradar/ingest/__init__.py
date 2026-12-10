"""Normalize, dedupe, prefilter and persist postings; seed + verify the watchlist.

Public API (implemented in submodules, re-exported here):
  normalize(raw: RawPosting) -> NormalizedJob
  async upsert_postings(session, company: Company | None, postings: list[RawPosting],
                        settings: AppSettingsOut) -> UpsertStats
  apply_prefilter(title: str, description: str, settings: AppSettingsOut) -> tuple[bool, str | None]
  async seed_watchlist(session) -> int            # idempotent; returns rows inserted
  async verify_companies(session, client, company_ids: list[int] | None = None) -> dict[str, int]
  async scrape_company(session, client, company, settings) -> UpsertStats
"""

from roleradar.ingest.normalize import NormalizedJob, normalize
from roleradar.ingest.prefilter import apply_prefilter
from roleradar.ingest.scrape import scrape_company
from roleradar.ingest.seed import seed_watchlist
from roleradar.ingest.upsert import UpsertStats, upsert_postings
from roleradar.ingest.verify import verify_companies

__all__ = [
    "NormalizedJob",
    "UpsertStats",
    "apply_prefilter",
    "normalize",
    "scrape_company",
    "seed_watchlist",
    "upsert_postings",
    "verify_companies",
]
