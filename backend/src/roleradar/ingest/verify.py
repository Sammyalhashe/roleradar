import asyncio
from collections import Counter

import httpx
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.models import Company, UserCompany, VerifyStatus, utcnow
from roleradar.scrapers import get_connector
from roleradar.scrapers.base import CompanyRef
from roleradar.scrapers.generic import GenericConnector

CONCURRENCY = 8
BOARD_ATS_TYPES = {"greenhouse", "ashby", "lever"}


def _ref(company: Company) -> CompanyRef:
    return CompanyRef(company.id, company.name, company.ats_type, company.slug, company.careers_url)


async def _check(client: httpx.AsyncClient, company: Company) -> tuple[str, str]:
    try:
        if company.ats_type in BOARD_ATS_TYPES:
            result = await get_connector(company.ats_type).probe(client, company.slug or "")
            ok, note = result.ok, result.message
        else:
            # Verification stays cheap: no headless browser, so JS-only pages land in needs_discovery.
            connector = (
                GenericConnector(use_playwright=False)
                if company.ats_type == "custom"
                else get_connector(company.ats_type)
            )
            postings = await connector.fetch(client, _ref(company))
            ok, note = bool(postings), f"{len(postings)} jobs"
    except Exception as exc:  # noqa: BLE001 - one bad company must not abort the batch
        return VerifyStatus.failed, f"{type(exc).__name__}: {exc}"[:300]
    return (VerifyStatus.ok if ok else VerifyStatus.needs_discovery), note


async def verify_companies(
    session: AsyncSession, client: httpx.AsyncClient, company_ids: list[int] | None = None
) -> dict[str, int]:
    if company_ids is None:
        followed = exists().where(UserCompany.company_id == Company.id, UserCompany.enabled)
        query = select(Company).where(followed)
    else:
        query = select(Company).where(Company.id.in_(company_ids))
    companies = list((await session.scalars(query)).all())

    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def bounded(company: Company) -> tuple[str, str]:
        async with semaphore:
            return await _check(client, company)

    outcomes = await asyncio.gather(*(bounded(c) for c in companies))
    counts: Counter[str] = Counter()
    for company, (status, note) in zip(companies, outcomes, strict=True):
        company.verify_status, company.verify_note, company.last_verified_at = status, note, utcnow()
        counts[status] += 1
    await session.commit()
    return {str(s): counts.get(s, 0) for s in VerifyStatus if s != VerifyStatus.unverified}
