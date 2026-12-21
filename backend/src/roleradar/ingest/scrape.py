import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import db
from roleradar.ingest.upsert import UpsertStats, upsert_postings
from roleradar.models import AGGREGATOR_ATS_TYPES, Company, utcnow
from roleradar.scrapers import get_connector
from roleradar.scrapers.base import CompanyRef

__all__ = ["AGGREGATOR_ATS_TYPES", "scrape_company"]


async def scrape_company(session: AsyncSession, client: httpx.AsyncClient, company: Company) -> UpsertStats:
    ref = CompanyRef(company.id, company.name, company.ats_type, company.slug, company.careers_url)
    postings = await get_connector(company.ats_type).fetch(client, ref)
    owner = None if company.ats_type in AGGREGATOR_ATS_TYPES else company
    async with db.write_lock:
        try:
            stats = await upsert_postings(session, owner, postings)
            company.last_scraped_at = utcnow()
            await session.commit()
        except Exception:
            await session.rollback()
            raise
    return stats
