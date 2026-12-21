import asyncio
import logging

import httpx

from roleradar.auth import scheduler_token
from roleradar.config import get_settings
from roleradar.tls import use_system_trust_store

log = logging.getLogger("roleradar.scheduler")
SCRAPE_ONLY = {"scrape": True, "discover": False, "rank": False}


def auth_headers() -> dict[str, str]:
    """The scheduler's bearer acts as the system, not as any user; it needs ROLERADAR_SECRET_KEY."""
    token = scheduler_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


async def _interval_minutes(client: httpx.AsyncClient) -> int:
    try:
        resp = await client.get("/api/admin/settings")
        resp.raise_for_status()
        return int(resp.json().get("sync_interval_minutes") or 0)
    except httpx.HTTPError as e:
        log.warning("settings unavailable: %s", e)
        return 0


async def trigger_sync(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/sync", json={})
    log.info("scheduled sync -> %s", resp.status_code)
    if resp.status_code == 402:
        log.warning("scheduled sync refused (%s); retrying scrape-only", resp.text[:200])
        resp = await client.post("/api/sync", json=SCRAPE_ONLY)
        log.info("scrape-only sync -> %s", resp.status_code)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    use_system_trust_store()
    settings = get_settings()
    if settings.access_enabled and not scheduler_token():
        log.warning("ROLERADAR_SECRET_KEY is unset, so the API will refuse scheduled syncs")
    async with httpx.AsyncClient(
        base_url=settings.api_base_for_scheduler, timeout=30, headers=auth_headers()
    ) as client:
        while True:
            minutes = settings.sync_interval_minutes or await _interval_minutes(client)
            if minutes <= 0:
                await asyncio.sleep(60)
                continue
            await asyncio.sleep(minutes * 60)
            try:
                await trigger_sync(client)
            except httpx.HTTPError as e:
                log.warning("scheduled sync failed: %s", e)


if __name__ == "__main__":
    asyncio.run(main())
