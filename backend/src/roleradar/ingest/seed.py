from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar.models import OWNER_ID, Company, UserCompany, VerifyStatus

PROP = "Prop Trading & Low-Latency"
AI = "AI, Compilers & Data Infrastructure"
CRYPTO = "Crypto Infrastructure"
BOARDS = "Boards & Aggregators"

UNCERTAIN_NOTE = "seed: board slug/url is a best guess, needs verification"

HN_KEYWORDS = "c++,rust,systems,low latency,infra"
BUILTIN_SEARCH_URL = (
    "https://builtin.com/jobs/dev-engineering/senior?city=New+York&state=New+York&country=USA&search=c%2B%2B"
)
BUILTIN_RUST_SEARCH_URL = (
    "https://builtin.com/jobs/dev-engineering/senior?city=New+York&state=New+York&country=USA&search=rust"
)


@dataclass(frozen=True)
class SeedEntry:
    name: str
    category: str
    ats_type: str
    slug: str | None = None
    careers_url: str | None = None
    uncertain: bool = False


def _custom(name: str, category: str, url: str) -> SeedEntry:
    return SeedEntry(name, category, "custom", careers_url=url, uncertain=True)


SEED_ENTRIES: list[SeedEntry] = [
    SeedEntry("Jane Street", PROP, "greenhouse", "janestreet"),
    SeedEntry("Jump Trading", PROP, "greenhouse", "jumptrading"),
    SeedEntry("Hudson River Trading", PROP, "greenhouse", "wehrtyou"),
    _custom("Citadel Securities", PROP, "https://www.citadelsecurities.com/careers/open-opportunities/"),
    _custom("Two Sigma", PROP, "https://www.twosigma.com/careers/"),
    SeedEntry("Optiver", PROP, "greenhouse", "optiverus"),
    SeedEntry("IMC Trading", PROP, "greenhouse", "imc"),
    SeedEntry("DRW", PROP, "greenhouse", "drweng"),
    SeedEntry("Tower Research Capital", PROP, "greenhouse", "towerresearchcapital"),
    SeedEntry("Five Rings", PROP, "greenhouse", "fiveringsllc"),
    SeedEntry("Clear Street", PROP, "greenhouse", "clearstreet"),
    SeedEntry("Virtu Financial", PROP, "greenhouse", "virtu"),
    SeedEntry("Aquatic Capital", PROP, "greenhouse", "aquaticcapitalmanagement"),
    SeedEntry("Anthropic", AI, "greenhouse", "anthropic"),
    SeedEntry("Databricks", AI, "greenhouse", "databricks"),
    SeedEntry("OpenAI", AI, "ashby", "openai"),
    SeedEntry("Cohere", AI, "ashby", "cohere"),
    SeedEntry("Pinecone", AI, "ashby", "pinecone"),
    SeedEntry("ClickHouse", AI, "ashby", "clickhouse"),
    SeedEntry("Modal", AI, "ashby", "modal"),
    SeedEntry("Modular", AI, "greenhouse", "modular", uncertain=True),
    SeedEntry("Together AI", AI, "greenhouse", "togetherai"),
    SeedEntry("Anyscale", AI, "ashby", "anyscale"),
    SeedEntry("Redpanda", AI, "ashby", "redpanda-data"),
    SeedEntry("Warp", AI, "ashby", "warp"),
    _custom("The Browser Company", AI, "https://thebrowser.company/careers/"),
    SeedEntry("Normal Computing", AI, "ashby", "normalcomputing"),
    SeedEntry("Cloudflare", AI, "greenhouse", "cloudflare"),
    SeedEntry("Datadog", AI, "greenhouse", "datadog"),
    SeedEntry("Kraken", CRYPTO, "ashby", "kraken.com"),
    SeedEntry("Coinbase", CRYPTO, "greenhouse", "coinbase"),
    SeedEntry("Paradigm", CRYPTO, "ashby", "paradigm"),
    SeedEntry("Wintermute", CRYPTO, "lever", "wintermute-trading"),
    SeedEntry("Firedancer / Jump Crypto", CRYPTO, "greenhouse", "jumpcrypto"),
    _custom("Anza", CRYPTO, "https://www.anza.xyz/careers"),
    SeedEntry("Monad (Category Labs)", CRYPTO, "ashby", "category-labs"),
    SeedEntry("Offchain Labs", CRYPTO, "lever", "offchainlabs"),
    SeedEntry("Uniswap Labs", CRYPTO, "ashby", "uniswap"),
    SeedEntry("FalconX", CRYPTO, "greenhouse", "falconx"),
    SeedEntry("Anchorage Digital", CRYPTO, "lever", "anchorage"),
    SeedEntry("Blockhouse", CRYPTO, "ashby", "blockhouse"),
    _custom("Trail of Bits", CRYPTO, "https://www.trailofbits.com/careers/"),
    SeedEntry("HN Who is Hiring", BOARDS, "hn", HN_KEYWORDS),
    SeedEntry("BuiltInNYC (C++)", BOARDS, "builtin", careers_url=BUILTIN_SEARCH_URL),
    SeedEntry("BuiltInNYC (Rust)", BOARDS, "builtin", careers_url=BUILTIN_RUST_SEARCH_URL),
]


async def seed_watchlist(session: AsyncSession, user_id: int = OWNER_ID) -> int:
    """Subscribe the user to the starter boards (creating missing ones); returns new subscriptions."""
    boards = {c.name.lower(): c for c in (await session.scalars(select(Company))).all()}
    followed = set(
        await session.scalars(select(UserCompany.company_id).where(UserCompany.user_id == user_id))
    )
    subscribed = 0
    for entry in SEED_ENTRIES:
        company = boards.get(entry.name.lower())
        if company is None:
            company = Company(
                name=entry.name,
                category=entry.category,
                ats_type=entry.ats_type,
                slug=entry.slug,
                careers_url=entry.careers_url,
                verify_status=VerifyStatus.unverified,
                verify_note=UNCERTAIN_NOTE if entry.uncertain else None,
            )
            session.add(company)
            await session.flush()
        elif company.id in followed:
            continue
        session.add(UserCompany(user_id=user_id, company_id=company.id, category=entry.category))
        subscribed += 1
    await session.commit()
    return subscribed
