import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

from mock_server import (
    ACCESS_AUD,
    ASHBY_SLUG,
    GREENHOUSE_SLUG,
    LEVER_SLUG,
    MockWorld,
    access_token,
    running_mock_world,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = REPO_ROOT / "frontend"
ARTIFACTS_DIR = Path(__file__).parent / "artifacts"
OWNER_EMAIL = "owner@example.com"
MOCK_COMPANIES = [
    {"name": "Mock HFT", "category": "Trading", "ats_type": "greenhouse", "slug": GREENHOUSE_SLUG},
    {"name": "Mock Chain Labs", "category": "Crypto", "ats_type": "ashby", "slug": ASHBY_SLUG},
    {"name": "Mock Fund", "category": "Trading", "ats_type": "lever", "slug": LEVER_SLUG},
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _frontend_is_stale() -> bool:
    index = FRONTEND_DIR / "dist" / "index.html"
    if not index.exists():
        return True
    sources = [p for folder in ("src", "public") for p in (FRONTEND_DIR / folder).rglob("*") if p.is_file()]
    sources += [FRONTEND_DIR / "index.html", FRONTEND_DIR / "package.json"]
    return any(p.stat().st_mtime > index.stat().st_mtime for p in sources if p.exists())


@pytest.fixture(scope="session")
def built_frontend() -> None:
    if _frontend_is_stale():
        subprocess.run(["npm", "--prefix", str(FRONTEND_DIR), "run", "build"], check=True)


@pytest.fixture(scope="session")
def mock_world() -> Iterator[MockWorld]:
    with running_mock_world() as world:
        yield world


def _wait_for_health(base_url: str, process: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"app exited early:\n{log_path.read_text()}")
        try:
            if httpx.get(f"{base_url}/api/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"app did not become healthy:\n{log_path.read_text()}")


@contextmanager
def launch_app(
    mock_world: MockWorld,
    data_dir: Path,
    extra_env: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Iterator[str]:
    log_path = data_dir / "app.log"
    port = _free_port()
    env = {
        **os.environ,
        "ROLERADAR_DATA_DIR": str(data_dir),
        "ROLERADAR_SEED_WATCHLIST": "false",
        "ROLERADAR_SKIP_SEED_VERIFICATION": "true",
        "ROLERADAR_DISABLE_PLAYWRIGHT": "1",
        "ROLERADAR_GREENHOUSE_BASE": mock_world.url,
        "ROLERADAR_ASHBY_BASE": mock_world.url,
        "ROLERADAR_ASHBY_JOBS_BASE": mock_world.url,
        "ROLERADAR_LEVER_BASE": mock_world.url,
        "ROLERADAR_HN_ALGOLIA_BASE": mock_world.url,
        "ROLERADAR_BUILTIN_BASE": mock_world.url,
        "ROLERADAR_LEETCODE_LIQUIDSLR_BASE": f"{mock_world.url}/leetcode/liquidslr",
        "ROLERADAR_LEETCODE_SNEHASISHROY_BASE": f"{mock_world.url}/leetcode/snehasishroy",
        "ROLERADAR_FETCH_ALLOWED_HOSTS": mock_world.url.removeprefix("http://"),
        "ROLERADAR_FRONTEND_DIST": str(FRONTEND_DIR / "dist"),
        **(extra_env or {}),
    }
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "roleradar.main:app", "--host", "127.0.0.1", f"--port={port}"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            _wait_for_health(base_url, process, log_path)
            for company in MOCK_COMPANIES:
                httpx.post(
                    f"{base_url}/api/companies", json=company, headers=headers, timeout=10
                ).raise_for_status()
            yield base_url
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


@pytest.fixture(scope="session")
def app_url(built_frontend, mock_world: MockWorld, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with launch_app(mock_world, tmp_path_factory.mktemp("roleradar-ui")) as url:
        yield url


@pytest.fixture
def api_app_url(built_frontend, mock_world: MockWorld, tmp_path: Path) -> Iterator[str]:
    with launch_app(mock_world, tmp_path) as url:
        yield url


@pytest.fixture
def access_app_url(built_frontend, mock_world: MockWorld, tmp_path: Path) -> Iterator[str]:
    """Behind (mock) Cloudflare Access: OWNER_EMAIL is the admin, anyone else a regular user."""
    env = {
        "ROLERADAR_ACCESS_TEAM_DOMAIN": mock_world.url,
        "ROLERADAR_ACCESS_AUD": ACCESS_AUD,
        "ROLERADAR_ADMIN_EMAILS": OWNER_EMAIL,
        "ROLERADAR_SECRET_KEY": Fernet.generate_key().decode(),
    }
    owner = {"Cf-Access-Jwt-Assertion": access_token(mock_world.url, OWNER_EMAIL)}
    with launch_app(mock_world, tmp_path, env, owner) as url:
        yield url


@pytest.fixture(scope="session")
def artifacts_dir() -> Path:
    ARTIFACTS_DIR.mkdir(exist_ok=True)
    return ARTIFACTS_DIR


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict) -> dict:
    return {**browser_context_args, "viewport": {"width": 1400, "height": 900}}
