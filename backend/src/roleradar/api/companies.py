import httpx
from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import ingest
from roleradar.api.deps import Session
from roleradar.models import Company, Job, VerifyStatus
from roleradar.schemas import CompanyCreate, CompanyOut, CompanyUpdate

router = APIRouter(prefix="/api/companies", tags=["companies"])


async def _out(session: Session, companies: list[Company]) -> list[CompanyOut]:
    counts = dict(
        (await session.execute(select(Job.company_id, func.count()).group_by(Job.company_id))).all()
    )
    result = []
    for c in companies:
        out = CompanyOut.model_validate(c)
        out.job_count = counts.get(c.id, 0)
        result.append(out)
    return result


async def _get_or_404(session: Session, company_id: int) -> Company:
    company = await session.get(Company, company_id)
    if company is None:
        raise HTTPException(404, "Company not found")
    return company


@router.get("", response_model=list[CompanyOut])
async def list_companies(session: Session) -> list[CompanyOut]:
    rows = (await session.execute(select(Company).order_by(Company.category, Company.name))).scalars().all()
    return await _out(session, list(rows))


def _stored_priority(fields: dict) -> dict:
    if "priority" in fields:
        fields["priority"] = None if fields["priority"] in (None, "normal") else fields["priority"]
    return fields


async def add_company(session: AsyncSession, body: CompanyCreate) -> Company:
    company = Company(**_stored_priority(body.model_dump()), verify_status=VerifyStatus.unverified)
    session.add(company)
    await session.commit()
    return company


@router.post("", response_model=CompanyOut, status_code=201)
async def create_company(session: Session, body: CompanyCreate) -> CompanyOut:
    return (await _out(session, [await add_company(session, body)]))[0]


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(session: Session, company_id: int, body: CompanyUpdate) -> CompanyOut:
    company = await _get_or_404(session, company_id)
    changes = _stored_priority(body.model_dump(exclude_unset=True))
    for k, v in changes.items():
        setattr(company, k, v)
    if {"slug", "ats_type", "careers_url"} & changes.keys():
        company.verify_status = VerifyStatus.unverified
    await session.commit()
    return (await _out(session, [company]))[0]


@router.delete("/{company_id}", status_code=204)
async def delete_company(session: Session, company_id: int) -> None:
    await session.delete(await _get_or_404(session, company_id))
    await session.commit()


@router.post("/verify", response_model=dict[str, int])
async def verify(session: Session, company_ids: list[int] | None = None) -> dict[str, int]:
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        return await ingest.verify_companies(session, client, company_ids)
