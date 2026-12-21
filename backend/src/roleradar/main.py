import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from roleradar import auth, db, mcp_server, secrets_store
from roleradar.ai.providers import cli_login
from roleradar.api import (
    applykit,
    companies,
    contacts,
    coverletter,
    jobs,
    prep,
    providers,
    resumes,
    sync,
    system,
)
from roleradar.api import push as push_api
from roleradar.applykit import runner as apply_kit_runner
from roleradar.config import get_settings
from roleradar.contacts import runner as contacts_runner
from roleradar.coverletter import runner as cover_letter_runner
from roleradar.prep import runner as prep_runner
from roleradar.sync import orchestrator
from roleradar.tls import use_system_trust_store

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
REVALIDATED_FILES = {"sw.js", "manifest.webmanifest"}


def configure_logging() -> None:
    """Own the `roleradar` logger so app lines reach stderr (journald) whatever uvicorn does to root."""
    logger = logging.getLogger("roleradar")
    logger.setLevel(get_settings().log_level.upper())
    logger.propagate = False
    if not logger.handlers:
        handler = mcp_server.BufferedStreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    use_system_trust_store()
    db.init_engine()
    await db.create_all()
    async with db.sessionmaker()() as session:
        await auth.require_access_for_multiple_users(session)
    secrets_store.warn_if_plaintext()
    await orchestrator.recover_interrupted()
    await prep_runner.recover_interrupted()
    await contacts_runner.recover_interrupted()
    await cover_letter_runner.recover_interrupted()
    await apply_kit_runner.recover_interrupted()
    await orchestrator.on_startup()
    try:
        async with app.state.mcp_session_manager.run():
            yield
    finally:
        await cli_login.cancel_all()


def create_app(frontend_dist: Path | None = None) -> FastAPI:
    app = FastAPI(title="RoleRadar", version="0.1.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=get_settings().allowed_host_list)
    routers = (system, resumes, jobs, prep, contacts, coverletter, applykit, companies, providers, sync)
    for module in (*routers, push_api):
        app.include_router(module.router)
    mcp_server.mount(app)

    dist = frontend_dist or Path(__import__("os").environ.get("ROLERADAR_FRONTEND_DIST", FRONTEND_DIST))
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        index = dist / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            candidate = dist / path
            if path and candidate != index and candidate.is_file() and dist in candidate.resolve().parents:
                headers = {"Cache-Control": "no-cache"} if path in REVALIDATED_FILES else None
                return FileResponse(candidate, headers=headers)
            # Nix store mtimes are all 1970, so caching or ETag revalidation would pin a stale build.
            return FileResponse(index, headers={"Cache-Control": "no-store"})

    return app


app = create_app()
