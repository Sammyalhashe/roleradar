import httpx
from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import ingest
from roleradar.api.deps import CurrentUser, Session
from roleradar.models import Company, Job, User, UserCompany, VerifyStatus
from roleradar.schemas import CompanyCreate, CompanyOut, CompanyUpdate, StarterWatchlistOut

router = APIRouter(prefix="/api/companies", tags=["companies"])
BOARD_FIELDS = {"name", "ats_type", "slug", "careers_url"}


async def _out(session: AsyncSession, subscriptions: list[tuple[Company, UserCompany]]) -> list[CompanyOut]:
    counts = dict(
        (await session.execute(select(Job.company_id, func.count()).group_by(Job.company_id))).all()
    )
    result = []
    for company, sub in subscriptions:
        out = CompanyOut.model_validate(company)
        out.category, out.enabled, out.priority = sub.category, sub.enabled, sub.priority or "normal"
        out.job_count = counts.get(company.id, 0)
        result.append(out)
    return result


def subscriptions_query(user_id: int):
    return (
        select(Company, UserCompany)
        .join(UserCompany, UserCompany.company_id == Company.id)
        .where(UserCompany.user_id == user_id)
        .order_by(UserCompany.category, Company.name)
    )


async def _subscription_or_404(
    session: AsyncSession, user: User, company_id: int
) -> tuple[Company, UserCompany]:
    found = (await session.execute(subscriptions_query(user.id).where(Company.id == company_id))).first()
    if found is None:
        raise HTTPException(404, "Company not found")
    return found[0], found[1]


@router.get("", response_model=list[CompanyOut])
async def list_companies(session: Session, user: CurrentUser) -> list[CompanyOut]:
    rows = (await session.execute(subscriptions_query(user.id))).all()
    return await _out(session, list(rows))


def _stored_priority(fields: dict) -> dict:
    if "priority" in fields:
        fields["priority"] = None if fields["priority"] in (None, "normal") else fields["priority"]
    return fields


async def find_board(session: AsyncSession, ats_type: str, slug: str | None, careers_url: str | None):
    if slug:
        return await session.scalar(select(Company).where(Company.ats_type == ats_type, Company.slug == slug))
    if careers_url:
        query = select(Company).where(Company.ats_type == ats_type, Company.careers_url == careers_url)
        return (await session.scalars(query)).first()
    return None


async def subscribe(
    session: AsyncSession, user_id: int, company: Company, category: str, priority: str | None, enabled: bool
) -> UserCompany:
    sub = await session.get(UserCompany, (user_id, company.id))
    if sub is None:
        sub = UserCompany(user_id=user_id, company_id=company.id)
        session.add(sub)
    sub.category, sub.priority, sub.enabled = category, priority, enabled
    return sub


async def add_company(
    session: AsyncSession, user_id: int, body: CompanyCreate
) -> tuple[Company, UserCompany]:
    """Find or create the shared board, then subscribe the user with their own category and priority."""
    fields = _stored_priority(body.model_dump())
    company = await find_board(session, body.ats_type, body.slug, body.careers_url)
    if company is None:
        company = Company(
            **{k: fields[k] for k in BOARD_FIELDS},
            category=body.category,
            verify_status=VerifyStatus.unverified,
        )
        session.add(company)
        await session.flush()
    sub = await subscribe(session, user_id, company, body.category, fields["priority"], body.enabled)
    await session.commit()
    return company, sub


@router.post("", response_model=CompanyOut, status_code=201)
async def create_company(session: Session, user: CurrentUser, body: CompanyCreate) -> CompanyOut:
    return (await _out(session, [await add_company(session, user.id, body)]))[0]


@router.post("/starter", response_model=StarterWatchlistOut)
async def add_starter_watchlist(session: Session, user: CurrentUser) -> StarterWatchlistOut:
    return StarterWatchlistOut(subscribed=await ingest.seed_watchlist(session, user.id))


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(
    session: Session, user: CurrentUser, company_id: int, body: CompanyUpdate
) -> CompanyOut:
    company, sub = await _subscription_or_404(session, user, company_id)
    changes = _stored_priority(body.model_dump(exclude_unset=True))
    board_changes = {k: v for k, v in changes.items() if k in BOARD_FIELDS and v != getattr(company, k)}
    for k, v in changes.items():
        if k not in BOARD_FIELDS:
            setattr(sub, k, v)
    if board_changes and not user.is_admin:
        company, sub = await _move_subscription(session, user, company, sub, board_changes)
    else:
        for k, v in board_changes.items():
            setattr(company, k, v)
        if {"slug", "ats_type", "careers_url"} & board_changes.keys():
            company.verify_status = VerifyStatus.unverified
    await session.commit()
    return (await _out(session, [(company, sub)]))[0]


async def _move_subscription(
    session: AsyncSession, user: User, company: Company, sub: UserCompany, board_changes: dict
) -> tuple[Company, UserCompany]:
    """Boards are shared, so a non-admin's edit points their own subscription at another board."""
    fields = {k: getattr(company, k) for k in BOARD_FIELDS} | board_changes
    target = await find_board(session, fields["ats_type"], fields["slug"], fields["careers_url"])
    if target is not None and target.id == company.id:
        raise HTTPException(403, "Only an admin can rename a shared board")
    if target is None:
        target = Company(**fields, category=sub.category, verify_status=VerifyStatus.unverified)
        session.add(target)
        await session.flush()
    category, priority, enabled = sub.category, sub.priority, sub.enabled
    await session.delete(sub)
    await session.flush()
    return target, await subscribe(session, user.id, target, category, priority, enabled)


@router.delete("/{company_id}", status_code=204)
async def delete_company(session: Session, user: CurrentUser, company_id: int) -> None:
    _, sub = await _subscription_or_404(session, user, company_id)
    await session.delete(sub)
    await session.commit()


@router.post("/verify", response_model=dict[str, int])
async def verify(session: Session, user: CurrentUser, company_ids: list[int] | None = None) -> dict[str, int]:
    enabled = select(UserCompany.company_id).where(UserCompany.user_id == user.id, UserCompany.enabled)
    mine = set(await session.scalars(enabled))
    targets = sorted(mine if company_ids is None else mine & set(company_ids))
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        return await ingest.verify_companies(session, client, targets)
