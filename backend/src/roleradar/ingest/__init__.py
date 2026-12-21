"""Normalize, dedupe, prefilter and persist postings; seed + verify the watchlist.

Public API (implemented in submodules, re-exported here):
  normalize(raw: RawPosting) -> NormalizedJob
  async upsert_postings(session, company: Company | None, postings: list[RawPosting],
                        discovered_for: int | None = None) -> UpsertStats
  apply_prefilter(job, settings: UserSettings) -> tuple[bool, str | None]
  async refilter_all(session) -> dict[int, int]   # per-user prefilter over visible jobs
  async seed_watchlist(session, user_id) -> int   # idempotent; returns new subscriptions
  async verify_companies(session, client, company_ids: list[int] | None = None) -> dict[str, int]
  async scrape_company(session, client, company) -> UpsertStats
"""

from roleradar.ingest.normalize import NormalizedJob, normalize
from roleradar.ingest.prefilter import apply_prefilter, refilter_all
from roleradar.ingest.scrape import scrape_company
from roleradar.ingest.seed import seed_watchlist
from roleradar.ingest.upsert import UpsertStats, upsert_postings
from roleradar.ingest.verify import verify_companies

__all__ = [
    "NormalizedJob",
    "UpsertStats",
    "apply_prefilter",
    "normalize",
    "refilter_all",
    "scrape_company",
    "seed_watchlist",
    "upsert_postings",
    "verify_companies",
]
