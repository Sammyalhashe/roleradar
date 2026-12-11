from datetime import datetime
from urllib.parse import urlsplit

import httpx
import pytest
import respx
from sqlalchemy import inspect, text
from test_resumes import _make_pdf

from roleradar import db, ranking
from roleradar.ai import tools
from roleradar.ai.providers import ProviderConfig
from roleradar.config import get_settings
from roleradar.models import Job, Resume, SyncRun
from roleradar.resumes import remote
from roleradar.schemas import SyncRequest
from roleradar.sync import orchestrator

PAGE = "https://cv.example/"
PDF = "application/pdf"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLERADAR_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.create_all()
    from roleradar.main import create_app

    app = create_app(frontend_dist=tmp_path / "no-dist")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def trust_example_hosts(monkeypatch):
    real_guard = tools.ensure_public_url

    async def guard(url, allowed=frozenset()):
        if (urlsplit(url).hostname or "").endswith(".example"):
            return None
        return await real_guard(url, allowed)

    monkeypatch.setattr(tools, "ensure_public_url", guard)


@pytest.fixture
def web():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


async def _import(client, url: str, label: str = "Main"):
    return await client.post(
        "/api/resumes/from-url", json={"url": url, "label": label, "track_tags": ["c++"]}
    )


async def test_page_with_several_pdfs_creates_one_resume_each(client, web):
    web.get(PAGE).respond(
        200,
        html="""<html><body>
        <embed src="systems.pdf" type="application/pdf">
        <a href="/quant.pdf#page=1" download>Quant</a>
        <a href="systems.pdf">again</a>
        <a href="/about">About</a>
        </body></html>""",
    )
    web.get(f"{PAGE}systems.pdf").respond(200, content=_make_pdf(["Systems engineer C++20 kernel bypass"]))
    web.get(f"{PAGE}quant.pdf").respond(200, content=_make_pdf(["Quant developer options pricing"]))

    resp = await _import(client, PAGE)

    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert [r["label"] for r in created] == ["Main · systems", "Main · quant"]
    assert [r["source_url"] for r in created] == [f"{PAGE}systems.pdf", f"{PAGE}quant.pdf"]
    assert "kernel bypass" in created[0]["text_preview"]
    assert "options pricing" in created[1]["text_preview"]
    assert all(r["file_type"] == "pdf" and r["track_tags"] == ["c++"] for r in created)

    again = await _import(client, PAGE)
    assert again.status_code == 409


async def test_direct_pdf_url_keeps_label(client, web):
    web.get(f"{PAGE}resume.pdf").respond(200, content=_make_pdf(["Rust and C++ engineer"]), headers={})

    resp = await _import(client, f"{PAGE}resume.pdf")

    assert resp.status_code == 201, resp.text
    [created] = resp.json()
    assert (created["label"], created["filename"]) == ("Main", "resume.pdf")


async def test_page_without_pdfs_uses_page_text(client, web):
    web.get(PAGE).respond(
        200, html="<html><body><h1>Jane Doe</h1><p>Low-latency C++ engineer</p></body></html>"
    )

    [created] = (await _import(client, PAGE)).json()

    assert created["file_type"] == "txt"
    assert "Low-latency C++ engineer" in created["text_preview"]


async def test_private_address_rejected(client):
    resp = await _import(client, "http://127.0.0.1:9/resume.pdf")
    assert resp.status_code == 400
    assert "not allowed" in resp.json()["detail"]


async def test_oversized_document_rejected_not_truncated(client, web, monkeypatch):
    monkeypatch.setattr(remote, "MAX_DOCUMENT_BYTES", 1000)
    web.get(f"{PAGE}big.pdf").respond(200, content=b"%PDF-1.4" + b"x" * 5000)

    assert (await _import(client, f"{PAGE}big.pdf")).status_code == 413


async def test_unreadable_linked_pdfs_fail_instead_of_importing_page_text(client, web):
    web.get(PAGE).respond(200, html='<embed src="gone.pdf">')
    web.get(f"{PAGE}gone.pdf").respond(404)

    assert (await _import(client, PAGE)).status_code == 502


def _naive(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp).replace(tzinfo=None)


async def test_connection_failure_is_a_bad_gateway_not_a_server_error(client, web):
    web.get(f"{PAGE}resume.pdf").mock(side_effect=httpx.ConnectError("handshake failure"))

    resp = await _import(client, f"{PAGE}resume.pdf")

    assert resp.status_code == 502
    assert "handshake failure" in resp.json()["detail"]


class FixedProvider:
    config = ProviderConfig(type="local", model="m")

    async def complete_json(self, system, user, schema):
        return {
            "fit_score": 70,
            "verdict": "Worth Applying",
            "comp_reality_check": "ok",
            "why_it_fits_this_resume": "fits",
            "buzzword_decode": [],
            "missing_or_watchouts": [],
        }


async def test_refresh_updates_only_on_change_and_marks_rankings_stale(client, web):
    route = web.get(f"{PAGE}resume.pdf")
    route.respond(200, content=_make_pdf(["Version one systems engineer"]))
    [created] = (await _import(client, f"{PAGE}resume.pdf")).json()
    async with db.sessionmaker()() as s:
        job = Job(
            company_name="Acme",
            source="greenhouse",
            canonical_url="https://x/1",
            title="Engineer",
            normalized_title="engineer",
            description="d",
            content_hash="h",
        )
        s.add(job)
        await s.commit()
        await ranking.rank_job(s, FixedProvider(), await s.get(Resume, created["id"]), job, 200_000)

    unchanged = (await client.post(f"/api/resumes/{created['id']}/refresh")).json()
    assert unchanged["content_hash"] == created["content_hash"]
    assert _naive(unchanged["updated_at"]) == _naive(created["updated_at"])
    assert unchanged["stale_ranking_count"] == 0

    route.respond(200, content=_make_pdf(["Version two quant developer"]))
    changed = (await client.post(f"/api/resumes/{created['id']}/refresh")).json()
    assert changed["content_hash"] != created["content_hash"]
    assert "Version two" in changed["text_preview"]
    assert changed["stale_ranking_count"] == 1


async def test_refresh_rejects_uploaded_resume(client):
    uploaded = (
        await client.post(
            "/api/resumes", data={"label": "F"}, files={"file": ("f.md", b"text", "text/markdown")}
        )
    ).json()
    assert (await client.post(f"/api/resumes/{uploaded['id']}/refresh")).status_code == 400


async def test_sync_refreshes_url_resumes_and_survives_unreachable_ones(client, web):
    a, b = web.get(f"{PAGE}a.pdf"), web.get(f"{PAGE}b.pdf")
    a.respond(200, content=_make_pdf(["Alpha original"]))
    b.respond(200, content=_make_pdf(["Bravo original"]))
    [first] = (await _import(client, f"{PAGE}a.pdf", "A")).json()
    [second] = (await _import(client, f"{PAGE}b.pdf", "B")).json()
    a.respond(200, content=_make_pdf(["Alpha revised"]))
    b.respond(503)
    async with db.sessionmaker()() as s:
        run = SyncRun(options={}, status="running", phase="queued", stats={}, log=[])
        s.add(run)
        await s.commit()

    await orchestrator._run(run.id, SyncRequest(scrape=False, discover=False, rank=False))

    async with db.sessionmaker()() as s:
        stored = await s.get(SyncRun, run.id)
        alpha, bravo = await s.get(Resume, first["id"]), await s.get(Resume, second["id"])
    assert stored.status == "succeeded"
    assert "Alpha revised" in alpha.extracted_text
    assert bravo.content_hash == second["content_hash"]
    messages = " ".join(entry["message"] if isinstance(entry, dict) else str(entry) for entry in stored.log)
    assert "Resume A updated" in messages and "Resume B: refresh failed" in messages


async def test_create_all_adds_new_nullable_columns_to_old_databases(tmp_path):
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE resumes (id INTEGER PRIMARY KEY, label VARCHAR(120))"))

    await db.create_all()

    async with engine.connect() as conn:
        columns = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("resumes")})
    await engine.dispose()
    assert "source_url" in columns
