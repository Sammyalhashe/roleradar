import httpx

from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.util import get_json_or_none, parse_iso, unescape_html

PAY_METADATA_HINTS = ("pay", "salary", "compensation")


def _pay_from_metadata(metadata: list[dict] | None) -> str | None:
    for entry in metadata or []:
        value = entry.get("value")
        if any(h in str(entry.get("name", "")).lower() for h in PAY_METADATA_HINTS) and value:
            return value if isinstance(value, str) else " - ".join(map(str, value))
    return None


class GreenhouseConnector:
    ats_type = "greenhouse"

    async def _jobs(self, client: httpx.AsyncClient, slug: str) -> list[dict] | None:
        base = get_settings().greenhouse_base.rstrip("/")
        data = await get_json_or_none(client, f"{base}/v1/boards/{slug}/jobs?content=true")
        return None if data is None else data.get("jobs", [])

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        jobs = await self._jobs(client, company.slug or "") or []
        return [
            RawPosting(
                source=self.ats_type,
                company_name=company.name,
                title=job["title"],
                url=job["absolute_url"],
                external_id=str(job["id"]),
                location=(job.get("location") or {}).get("name", ""),
                description=unescape_html(job.get("content")),
                description_is_html=True,
                posted_at=parse_iso(job.get("updated_at")),
                salary_text=_pay_from_metadata(job.get("metadata")),
            )
            for job in jobs
        ]

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        jobs = await self._jobs(client, slug)
        if jobs is None:
            return ProbeResult(False, 0, "board not found (404)")
        if not jobs:
            return ProbeResult(False, 0, "board is empty")
        return ProbeResult(True, len(jobs), f"{len(jobs)} jobs")
