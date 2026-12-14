import asyncio

import httpx
import pytest
import respx

from roleradar import db
from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.api.deps import save_app_settings
from roleradar.config import get_settings
from roleradar.models import Provider, SyncRun
from roleradar.schemas import AppSettingsOut, SyncRequest
from roleradar.sync import orchestrator

VENICE = "https://venice.test/api/v1"
OPENROUTER = "https://openrouter.test/api/v1"
SCRAPE_ONLY = SyncRequest(scrape=True, discover=False, rank=False)


@pytest.fixture
async def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await db.create_all()
    yield engine
    await orchestrator_idle()
    await engine.dispose()
    get_settings.cache_clear()


async def orchestrator_idle() -> None:
    if orchestrator._current is not None:
        await asyncio.gather(orchestrator._current[1], return_exceptions=True)


@pytest.fixture(autouse=True)
def idle_orchestrator(monkeypatch):
    async def finished(run_id, request):
        return None

    monkeypatch.setattr(orchestrator, "_run", finished)
    monkeypatch.setattr(orchestrator, "_current", None)


def venice(base_url: str = VENICE):
    return build_provider(ProviderConfig(type="venice", model="m", base_url=base_url, api_key="k"))


def openrouter():
    return build_provider(ProviderConfig(type="openrouter", model="m", base_url=OPENROUTER, api_key="k"))


async def activate(type_: str, base_url: str, model: str = "m") -> None:
    async with db.sessionmaker()() as session:
        session.add(Provider(type=type_, name="P", model=model, base_url=base_url, is_active=True))
        await session.commit()


async def test_venice_balance_is_read_from_the_usd_field():
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(
            200, json={"data": {"balances": {"USD": 5.0, "DIEM": 0}}}
        )
        status = await venice().check_credits()
    assert (status.ok, status.balance_usd) == (True, 5.0)


async def test_venice_zero_balance_is_reported_as_zero():
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 0}}})
        status = await venice().check_credits()
    assert (status.ok, status.balance_usd) == (True, 0.0)


@pytest.mark.parametrize(
    "body",
    [
        {"data": {"balances": {"USD": "5.00"}}},
        {"data": {"balances": {"USD": True}}},
        {"data": {"balances": {"DIEM": 3}}},
        {"data": {"balances": {"USD": 0, "DIEM": 12}}},
        {"data": {"rateLimits": []}},
        {"balance": 5},
        ["unexpected"],
    ],
)
async def test_venice_unknown_shape_falls_back_to_the_probe(body):
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json=body)
        web.get(f"{VENICE}/models").respond(200, json={"data": [{"id": "m"}]})
        status = await venice().check_credits()
    assert (status.ok, status.balance_usd) == (True, None)


async def test_venice_missing_endpoint_falls_back_to_a_failing_probe():
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(404)
        web.get(f"{VENICE}/models").respond(402, text="no credit")
        status = await venice().check_credits()
    assert status.ok is False
    assert "402" in status.detail


async def test_venice_rejected_key_is_not_ok_without_probing():
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(402, text="nope")
        status = await venice().check_credits()
    assert status.ok is False
    assert "402" in status.detail


async def test_openrouter_balance_is_credits_minus_usage():
    with respx.mock() as web:
        web.get(f"{OPENROUTER}/credits").respond(
            200, json={"data": {"total_credits": 10.0, "total_usage": 9.88}}
        )
        status = await openrouter().check_credits()
    assert status.ok is True
    assert status.balance_usd == pytest.approx(0.12)


async def test_openrouter_unknown_shape_falls_back_to_the_probe():
    with respx.mock() as web:
        web.get(f"{OPENROUTER}/credits").respond(200, json={"data": {}})
        web.get(f"{OPENROUTER}/models").respond(200, json={"data": [{"id": "m"}]})
        web.get(f"{OPENROUTER}/key").respond(200, json={})
        status = await openrouter().check_credits()
    assert (status.ok, status.balance_usd) == (True, None)


async def test_probe_providers_report_a_failed_connection_as_not_ok():
    provider = build_provider(
        ProviderConfig(type="openai", model="m", base_url="https://openai.test/v1", api_key="k")
    )
    with respx.mock() as web:
        web.get("https://openai.test/v1/models/m").respond(402, text="out of credit")
        status = await provider.check_credits()
    assert status.ok is False
    assert status.balance_usd is None
    assert "402" in status.detail


async def test_low_balance_refuses_a_ranking_sync(engine):
    await activate("venice", VENICE)
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 0.12}}})
        with pytest.raises(orchestrator.InsufficientCredits) as refused:
            await orchestrator.start(SyncRequest(scrape=False, discover=False, rank=True))
    assert "$0.12" in str(refused.value)
    assert "$0.50" in str(refused.value)
    assert "scrape-only" in str(refused.value)


async def test_enough_balance_allows_the_sync(engine):
    await activate("venice", VENICE)
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 5.0}}})
        run = await orchestrator.start(SyncRequest())
    assert isinstance(run, SyncRun)


async def test_minimum_comes_from_app_settings(engine):
    await activate("venice", VENICE)
    async with db.sessionmaker()() as session:
        await save_app_settings(session, AppSettingsOut(min_credit_usd=10))
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 5.0}}})
        with pytest.raises(orchestrator.InsufficientCredits):
            await orchestrator.start(SyncRequest())


async def test_openrouter_credits_gate_the_sync(engine):
    await activate("openrouter", OPENROUTER)
    with respx.mock() as web:
        web.get(f"{OPENROUTER}/credits").respond(200, json={"data": {"total_credits": 1, "total_usage": 1}})
        with pytest.raises(orchestrator.InsufficientCredits):
            await orchestrator.start(SyncRequest())


async def test_probe_402_refuses_the_sync(engine):
    await activate("openai", "https://openai.test/v1")
    with respx.mock() as web:
        web.get("https://openai.test/v1/models/m").respond(402, text="out of credit")
        with pytest.raises(orchestrator.InsufficientCredits) as refused:
            await orchestrator.start(SyncRequest())
    assert "402" in str(refused.value)


async def test_force_skips_the_check(engine):
    await activate("venice", VENICE)
    with respx.mock(assert_all_called=False) as web:
        route = web.get(f"{VENICE}/api_keys/rate_limits").respond(
            200, json={"data": {"balances": {"USD": 0}}}
        )
        run = await orchestrator.start(SyncRequest(), force=True)
    assert isinstance(run, SyncRun)
    assert not route.called


async def test_scrape_only_never_checks_credit(engine):
    await activate("venice", VENICE)
    with respx.mock(assert_all_called=False) as web:
        route = web.get(f"{VENICE}/api_keys/rate_limits").respond(
            200, json={"data": {"balances": {"USD": 0}}}
        )
        run = await orchestrator.start(SCRAPE_ONLY)
    assert isinstance(run, SyncRun)
    assert not route.called


async def test_no_active_provider_skips_the_check(engine):
    run = await orchestrator.start(SyncRequest())
    assert isinstance(run, SyncRun)


async def test_running_sync_is_reported_before_any_credit_call(engine):
    await activate("venice", VENICE)
    release = asyncio.Event()

    async def blocked(run_id, request):
        await release.wait()

    orchestrator._run = blocked
    await orchestrator.start(SCRAPE_ONLY)
    with respx.mock(assert_all_called=False) as web:
        route = web.get(f"{VENICE}/api_keys/rate_limits")
        with pytest.raises(orchestrator.SyncAlreadyRunning):
            await orchestrator.start(SyncRequest())
    release.set()
    assert not route.called


@pytest.fixture
async def client(engine, tmp_path):
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "none")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_api_sync_maps_insufficient_credit_to_402(client):
    await activate("venice", VENICE)
    with respx.mock() as web:
        web.get(f"{VENICE}/api_keys/rate_limits").respond(200, json={"data": {"balances": {"USD": 0.12}}})
        resp = await client.post("/api/sync", json={})
    assert resp.status_code == 402
    assert "$0.12" in resp.json()["detail"]


async def test_api_sync_scrape_only_is_accepted_without_credit(client):
    await activate("venice", VENICE)
    resp = await client.post("/api/sync", json={"scrape": True, "discover": False, "rank": False})
    assert resp.status_code == 202
