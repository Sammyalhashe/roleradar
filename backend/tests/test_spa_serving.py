import httpx
import pytest

from roleradar import db
from roleradar.config import get_settings


@pytest.fixture
async def spa_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" src="/assets/index-abc123.js"></script>')
    (dist / "assets" / "index-abc123.js").write_text("console.log('app')")
    (dist / "sw.js").write_text("self.addEventListener('push', () => {})")
    (dist / "manifest.webmanifest").write_text('{"name": "RoleRadar"}')
    from roleradar.main import create_app

    app = create_app(frontend_dist=dist)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.mark.parametrize("path", ["/", "/resumes/3", "/index.html"])
async def test_index_is_never_cached_so_deploys_take_effect(spa_client, path):
    # Nix store files all have mtime 1970: heuristic caching keeps a stale index.html for years
    # and its mtime+size ETag can match across builds, so a revalidation would also be stale.
    resp = await spa_client.get(path)
    assert resp.status_code == 200
    assert "index-abc123.js" in resp.text
    assert resp.headers["cache-control"] == "no-store"


async def test_hashed_assets_stay_cacheable(spa_client):
    resp = await spa_client.get("/assets/index-abc123.js")
    assert resp.status_code == 200
    assert "no-store" not in resp.headers.get("cache-control", "")


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/sw.js", "text/javascript"), ("/manifest.webmanifest", "application/manifest+json")],
)
async def test_pwa_files_always_revalidate_so_updates_reach_installed_apps(spa_client, path, content_type):
    # Same 1970 mtime problem as index.html; no-cache (not no-store) still allows conditional requests.
    resp = await spa_client.get(path)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith(content_type)
    assert resp.headers["cache-control"] == "no-cache"
