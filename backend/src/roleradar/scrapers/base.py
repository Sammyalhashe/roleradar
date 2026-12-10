from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx


@dataclass(frozen=True)
class CompanyRef:
    id: int | None
    name: str
    ats_type: str
    slug: str | None
    careers_url: str | None = None


@dataclass
class RawPosting:
    """A posting as returned by a source, before normalization."""

    source: str
    company_name: str
    title: str
    url: str
    external_id: str | None = None
    location: str = ""
    description: str = ""
    description_is_html: bool = False
    posted_at: datetime | None = None
    salary_text: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    workplace_type: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProbeResult:
    ok: bool
    job_count: int = 0
    message: str = ""


class Connector(Protocol):
    ats_type: str

    async def fetch(self, client: httpx.AsyncClient, company: CompanyRef) -> list[RawPosting]: ...

    async def probe(self, client: httpx.AsyncClient, slug: str) -> ProbeResult: ...
