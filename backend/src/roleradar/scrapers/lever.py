import httpx

from roleradar.config import get_settings
from roleradar.scrapers.base import CompanyRef, ProbeResult, RawPosting
from roleradar.scrapers.util import from_millis, get_json_or_none, unescape_html


def _description(job: dict) -> str:
    parts = [job.get("descriptionPlain") or ""]
    for section in job.get("lists") or []:
        parts.append(f"{section.get('text', '')}\n{unescape_html(section.get('content'))}")
    parts.append(job.get("additionalPlain") or "")
    return "\n\n".join(p for p in parts if p.strip())


def _salary(job: dict) -> tuple[str | None, int | None, int | None]:
    salary = job.get("salaryRange")
    if not salary:
        return None, None, None
    low, high = salary.get("min"), salary.get("max")
    currency = salary.get("currency", "USD")
    text = f"{currency} {low:,} - {high:,} ({salary.get('interval', '')})" if low and high else None
    if "year" in str(salary.get("interval", "")):
        return text, low, high
    return text, None, None


class LeverConnector:
    ats_type = "lever"

    async def _jobs(self, client: httpx.AsyncClient, slug: str) -> list[dict] | None:
        base = get_settings().lever_base.rstrip("/")
        return await get_json_or_none(client, f"{base}/v0/postings/{slug}?mode=json")

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]:
        postings = []
        for job in await self._jobs(client, company.slug or "") or []:
            salary_text, salary_min, salary_max = _salary(job)
            postings.append(
                RawPosting(
                    source=self.ats_type,
                    company_name=company.name,
                    title=job["text"],
                    url=job["hostedUrl"],
                    external_id=job.get("id"),
                    location=(job.get("categories") or {}).get("location") or "",
                    description=_description(job),
                    posted_at=from_millis(job.get("createdAt")),
                    salary_text=salary_text,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    workplace_type=job.get("workplaceType"),
                )
            )
        return postings

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult:
        jobs = await self._jobs(client, slug)
        if jobs is None:
            return ProbeResult(False, 0, "board not found (404)")
        if not jobs:
            return ProbeResult(False, 0, "board is empty")
        return ProbeResult(True, len(jobs), f"{len(jobs)} jobs")
