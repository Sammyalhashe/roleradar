import httpx

from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.util import get_json_or_none, parse_iso


class AshbyConnector:
    ats_type = "ashby"

    async def _jobs(self, client: httpx.AsyncClient, slug: str) -> list[dict] | None:
        base = get_settings().ashby_base.rstrip("/")
        data = await get_json_or_none(client, f"{base}/posting-api/job-board/{slug}?includeCompensation=true")
        return None if data is None else data.get("jobs", [])

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        jobs = await self._jobs(client, company.slug or "") or []
        return [
            RawPosting(
                source=self.ats_type,
                company_name=company.name,
                title=job["title"],
                url=job["jobUrl"],
                external_id=job.get("id"),
                location=job.get("location") or "",
                description=job.get("descriptionHtml") or job.get("descriptionPlain") or "",
                description_is_html=bool(job.get("descriptionHtml")),
                posted_at=parse_iso(job.get("publishedAt")),
                salary_text=(job.get("compensation") or {}).get("compensationTierSummary"),
                workplace_type="Remote" if job.get("isRemote") else job.get("workplaceType"),
            )
            for job in jobs
            if job.get("isListed", True)
        ]

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        jobs = await self._jobs(client, slug)
        if jobs is None:
            return ProbeResult(False, 0, "board not found (404)")
        if not jobs:
            return ProbeResult(False, 0, "board is empty")
        return ProbeResult(True, len(jobs), f"{len(jobs)} jobs")
