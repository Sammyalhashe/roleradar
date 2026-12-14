import asyncio
import io
from datetime import timedelta

import httpx
import pytest
from docx import Document
from sqlalchemy import select, update

from roleradar import db, ranking
from roleradar.ai.providers import LLMProvider, ProviderConfig
from roleradar.config import get_settings
from roleradar.coverletter import export, runner
from roleradar.models import CoverLetter, Job, Provider, Resume

SAMPLE = "Dear Hiring Team,\n\nI like shipping boring, reliable systems.\n\nCheers,\nAlex"
LETTER = "Dear Acme team,\n\nI built a lock-free gateway.\n\nSincerely,\nAlex Trader"


class LetterProvider(LLMProvider):
    def __init__(self):
        self.config = ProviderConfig(type="openai", model="m")
        self.calls: list[dict] = []
        self.fail: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.reply: dict = {"letter": LETTER}

    async def test_connection(self):
        raise NotImplementedError

    async def run_agent(self, system, user, tools, max_steps=8):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.calls.append({"system": system, "user": user, "schema": json_schema, "web_search": web_search})
        if self.gate:
            await self.gate.wait()
        if self.fail:
            raise self.fail
        return self.reply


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
    await runner.wait_idle()
    await db.dispose_engine()
    get_settings.cache_clear()


@pytest.fixture
def provider(monkeypatch):
    fake = LetterProvider()
    monkeypatch.setattr(runner, "build_provider", lambda config: fake)
    return fake


async def _setup(with_provider: bool = True, sample: str | None = None) -> tuple[int, int]:
    async with db.sessionmaker()() as s:
        resume = Resume(
            label="Systems",
            filename="r.md",
            file_type="md",
            file_path="/dev/null",
            extracted_text="Alex Trader. Built a lock-free gateway in C++.",
            content_hash="r",
            cover_letter_sample=sample,
        )
        job = Job(
            company_name="Acme",
            source="greenhouse",
            canonical_url="https://acme.example/jobs/1",
            title="Low-latency C++ Engineer",
            normalized_title="low-latency c++ engineer",
            description="Lock-free, atomics, kernel bypass.",
            content_hash="job-v1",
        )
        s.add_all([resume, job])
        if with_provider:
            s.add(Provider(type="openai", name="OA", model="m", is_active=True))
        await s.commit()
        return resume.id, job.id


async def _rank(resume_id: int, job_id: int) -> None:
    class Ranker:
        config = ProviderConfig(type="openai", model="m")

        async def complete_json(self, system, user, schema):
            return {
                "fit_score": 60,
                "verdict": "Worth Applying",
                "comp_reality_check": "ok",
                "why_it_fits_this_resume": "owns the gateway work",
                "buzzword_decode": [],
                "missing_or_watchouts": ["No Rust"],
            }

    async with db.sessionmaker()() as s:
        await ranking.rank_job(s, Ranker(), await s.get(Resume, resume_id), await s.get(Job, job_id), 200_000)


def _path(resume_id: int, job_id: int) -> str:
    return f"/api/resumes/{resume_id}/jobs/{job_id}/cover-letter"


async def _generate(client, resume_id, job_id, **body) -> dict:
    started = await client.post(_path(resume_id, job_id), json=body)
    assert started.status_code == 202, started.text
    await runner.wait_idle()
    return (await client.get(_path(resume_id, job_id))).json()


def _docx(*paragraphs: str) -> bytes:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --- sample upload, paste and clear -----------------------------------------------------------


async def _resume_id(client) -> int:
    files = {"file": ("r.md", b"# Alex\nC++ engineer", "text/markdown")}
    resp = await client.post("/api/resumes", data={"label": "R"}, files=files)
    assert resp.status_code == 201, resp.text
    assert resp.json()["has_cover_letter_sample"] is False
    assert resp.json()["cover_letter_sample_filename"] is None
    assert resp.json()["cover_letter_sample_preview"] == ""
    return resp.json()["id"]


async def test_paste_sample_then_clear_with_empty_string(client):
    rid = await _resume_id(client)
    pasted = await client.patch(f"/api/resumes/{rid}", json={"cover_letter_sample": SAMPLE})
    assert pasted.json()["has_cover_letter_sample"] is True
    assert pasted.json()["cover_letter_sample_filename"] is None
    assert pasted.json()["cover_letter_sample_preview"] == SAMPLE

    cleared = await client.patch(f"/api/resumes/{rid}", json={"cover_letter_sample": ""})
    assert cleared.json()["has_cover_letter_sample"] is False
    assert cleared.json()["cover_letter_sample_preview"] == ""


async def test_preview_is_the_first_300_characters(client):
    rid = await _resume_id(client)
    out = await client.patch(f"/api/resumes/{rid}", json={"cover_letter_sample": "x" * 1000})
    assert out.json()["cover_letter_sample_preview"] == "x" * 300


async def test_upload_txt_and_docx_samples_keep_text_and_filename(client):
    rid = await _resume_id(client)
    url = f"/api/resumes/{rid}/cover-letter-sample"

    txt = await client.put(url, files={"file": ("letter.txt", SAMPLE.encode(), "text/plain")})
    assert txt.status_code == 200, txt.text
    assert txt.json()["cover_letter_sample_filename"] == "letter.txt"
    assert txt.json()["cover_letter_sample_preview"].startswith("Dear Hiring Team")

    docx = await client.put(url, files={"file": ("mine.docx", _docx("Dear Team,", "I ship things."), "x")})
    assert docx.status_code == 200, docx.text
    assert docx.json()["cover_letter_sample_filename"] == "mine.docx"
    assert "I ship things." in docx.json()["cover_letter_sample_preview"]


async def test_sample_upload_errors_say_cover_letter(client):
    rid = await _resume_id(client)
    url = f"/api/resumes/{rid}/cover-letter-sample"
    unsupported = await client.put(url, files={"file": ("x.exe", b"x")})
    assert unsupported.status_code == 415
    assert "cover letter" in unsupported.json()["detail"].lower()
    empty = await client.put(url, files={"file": ("x.txt", b"   ")})
    assert empty.status_code == 422
    missing = await client.put("/api/resumes/999/cover-letter-sample", files={"file": ("x.txt", b"x")})
    assert missing.status_code == 404


async def test_resume_uploads_still_reject_docx(client):
    resp = await client.post("/api/resumes", data={"label": "x"}, files={"file": ("cv.docx", _docx("hi"))})
    assert resp.status_code == 415


async def test_delete_sample_clears_text_and_filename(client):
    rid = await _resume_id(client)
    url = f"/api/resumes/{rid}/cover-letter-sample"
    await client.put(url, files={"file": ("letter.txt", SAMPLE.encode())})
    gone = await client.delete(url)
    assert gone.status_code == 200
    assert gone.json()["has_cover_letter_sample"] is False
    assert gone.json()["cover_letter_sample_filename"] is None
    assert (await client.get(f"/api/resumes/{rid}")).json()["has_cover_letter_sample"] is False


# --- generation ---------------------------------------------------------------------------------


async def test_generate_goes_pending_then_ready(client, provider):
    resume_id, job_id = await _setup()
    assert (await client.get(_path(resume_id, job_id))).json() is None
    provider.gate = asyncio.Event()

    started = await client.post(_path(resume_id, job_id), json={})
    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    provider.gate.set()
    await runner.wait_idle()

    letter = (await client.get(_path(resume_id, job_id))).json()
    assert letter["status"] == "ready", letter
    assert letter["body"] == LETTER
    assert letter["edited"] is False and letter["stale"] is False
    assert provider.calls[0]["schema"]["required"] == ["letter"]
    assert provider.calls[0]["web_search"] is False
    assert "cover letter writer" in provider.calls[0]["system"]


async def test_post_without_a_body_is_accepted(client, provider):
    resume_id, job_id = await _setup()
    assert (await client.post(_path(resume_id, job_id))).status_code == 202


async def test_prompt_has_resume_job_and_hints_but_no_sample_by_default(client, provider):
    resume_id, job_id = await _setup()
    await _rank(resume_id, job_id)
    await _generate(client, resume_id, job_id)

    user = provider.calls[0]["user"]
    assert "lock-free gateway in C++" in user
    assert "Low-latency C++ Engineer" in user and "Acme" in user
    assert "owns the gateway work" in user and "No Rust" in user
    assert "boring, reliable systems" not in user


async def test_prompt_includes_the_sample_only_when_one_is_set(client, provider):
    resume_id, job_id = await _setup(sample=SAMPLE)
    await _generate(client, resume_id, job_id)
    assert "boring, reliable systems" in provider.calls[0]["user"]


async def test_long_sample_is_capped(client, provider):
    resume_id, job_id = await _setup(sample="a" * 20_000)
    await _generate(client, resume_id, job_id)
    assert provider.calls[0]["user"].count("a") < 7_000


async def test_regenerate_sends_previous_draft_and_notes(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    provider.reply = {"letter": "Shorter letter."}

    notes = "shorter, lead with the gateway"
    letter = await _generate(client, resume_id, job_id, instructions=notes, force=True)

    user = provider.calls[1]["user"]
    assert LETTER in user
    assert "Revise this draft: shorter, lead with the gateway" in user
    assert letter["body"] == "Shorter letter."
    assert letter["instructions"] == "shorter, lead with the gateway"
    assert "Revise this draft" not in provider.calls[0]["user"]


async def test_ready_letter_is_not_regenerated_unless_forced(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    await client.post(_path(resume_id, job_id), json={})
    await runner.wait_idle()
    assert len(provider.calls) == 1


async def test_failure_is_recorded_and_retry_works(client, provider):
    resume_id, job_id = await _setup()
    provider.fail = RuntimeError("model fell over")
    letter = await _generate(client, resume_id, job_id)
    assert letter["status"] == "failed"
    assert "model fell over" in letter["error"]

    provider.fail = None
    retried = await _generate(client, resume_id, job_id)
    assert retried["status"] == "ready" and retried["error"] is None


async def test_empty_letter_from_the_model_fails(client, provider):
    resume_id, job_id = await _setup()
    provider.reply = {"letter": "  "}
    assert (await _generate(client, resume_id, job_id))["status"] == "failed"


async def test_no_active_provider_is_409(client, provider):
    resume_id, job_id = await _setup(with_provider=False)
    resp = await client.post(_path(resume_id, job_id), json={})
    assert resp.status_code == 409
    assert (await client.get(_path(resume_id, job_id))).json() is None


async def test_unknown_resume_or_job_is_404(client, provider):
    resume_id, job_id = await _setup()
    assert (await client.get(_path(resume_id + 9, job_id))).status_code == 404
    assert (await client.post(_path(resume_id, job_id + 9), json={})).status_code == 404


async def test_pending_letter_is_not_started_twice(client, provider):
    resume_id, job_id = await _setup()
    provider.gate = asyncio.Event()
    await client.post(_path(resume_id, job_id), json={})
    await client.post(_path(resume_id, job_id), json={"force": True})
    provider.gate.set()
    await runner.wait_idle()
    assert len(provider.calls) == 1


# --- staleness -----------------------------------------------------------------------------------


async def test_stale_after_job_resume_or_sample_change(client, provider):
    resume_id, job_id = await _setup(sample=SAMPLE)
    assert (await _generate(client, resume_id, job_id))["stale"] is False

    async def mutate(model, ident, **values):
        async with db.sessionmaker()() as s:
            await s.execute(update(model).where(model.id == ident).values(**values))
            await s.commit()

    await mutate(Job, job_id, content_hash="job-v2")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True
    await _generate(client, resume_id, job_id, force=True)
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is False

    await mutate(Resume, resume_id, extracted_text="Different resume")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True
    await _generate(client, resume_id, job_id, force=True)

    await mutate(Resume, resume_id, cover_letter_sample="A different sample")
    assert (await client.get(_path(resume_id, job_id))).json()["stale"] is True


# --- edits and recovery --------------------------------------------------------------------------


async def test_edit_saves_body_and_marks_edited(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    saved = await client.put(_path(resume_id, job_id), json={"body": "My own words."})
    assert saved.status_code == 200
    assert saved.json()["body"] == "My own words." and saved.json()["edited"] is True
    assert (await client.get(_path(resume_id, job_id))).json()["body"] == "My own words."

    regenerated = await _generate(client, resume_id, job_id, force=True)
    assert regenerated["edited"] is False and regenerated["body"] == LETTER


async def test_edit_without_a_letter_or_while_pending_is_rejected(client, provider):
    resume_id, job_id = await _setup()
    assert (await client.put(_path(resume_id, job_id), json={"body": "x"})).status_code == 404
    provider.gate = asyncio.Event()
    await client.post(_path(resume_id, job_id), json={})
    assert (await client.put(_path(resume_id, job_id), json={"body": "x"})).status_code == 409
    provider.gate.set()


async def test_recover_interrupted_fails_pending_letters(client, provider):
    resume_id, job_id = await _setup()
    async with db.sessionmaker()() as s:
        s.add(CoverLetter(job_id=job_id, resume_id=resume_id, status="pending"))
        await s.commit()
    await runner.recover_interrupted()
    letter = (await client.get(_path(resume_id, job_id))).json()
    assert letter["status"] == "failed" and "restart" in letter["error"]


async def test_stuck_pending_letter_can_be_restarted_after_timeout(client, provider, monkeypatch):
    resume_id, job_id = await _setup()
    async with db.sessionmaker()() as s:
        s.add(CoverLetter(job_id=job_id, resume_id=resume_id, status="pending"))
        await s.commit()
    monkeypatch.setattr(runner, "PENDING_TIMEOUT", timedelta(0))
    assert (await _generate(client, resume_id, job_id))["status"] == "ready"


async def test_deleting_the_resume_removes_its_letters(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    async with db.sessionmaker()() as s:
        await s.delete(await s.get(Resume, resume_id))
        await s.commit()
        assert (await s.scalars(select(CoverLetter))).all() == []


# --- downloads -----------------------------------------------------------------------------------


async def test_download_docx_is_a_zip_with_the_letter(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    resp = await client.get(f"{_path(resume_id, job_id)}/download", params={"format": "docx"})
    assert resp.status_code == 200
    assert resp.content[:2] == b"PK"
    assert "Cover Letter - Acme - Low-latency C++ Engineer.docx" in resp.headers["content-disposition"]
    assert resp.headers["content-disposition"].startswith("attachment")
    paragraphs = [p.text for p in Document(io.BytesIO(resp.content)).paragraphs]
    assert paragraphs == ["Dear Acme team,", "I built a lock-free gateway.", "Sincerely,\nAlex Trader"]


async def test_download_pdf_handles_curly_quotes_and_dashes(client, provider):
    resume_id, job_id = await _setup()
    provider.reply = {"letter": "I’m “thrilled” — really… 中"}
    await _generate(client, resume_id, job_id)
    resp = await client.get(f"{_path(resume_id, job_id)}/download", params={"format": "pdf"})
    assert resp.status_code == 200
    assert resp.content[:4] == b"%PDF"
    assert resp.headers["content-type"] == "application/pdf"
    assert ".pdf" in resp.headers["content-disposition"]


async def test_download_uses_the_edited_text(client, provider):
    resume_id, job_id = await _setup()
    await _generate(client, resume_id, job_id)
    await client.put(_path(resume_id, job_id), json={"body": "Edited paragraph."})
    resp = await client.get(f"{_path(resume_id, job_id)}/download", params={"format": "docx"})
    assert [p.text for p in Document(io.BytesIO(resp.content)).paragraphs] == ["Edited paragraph."]


async def test_download_rejects_bad_format_and_missing_letter(client, provider):
    resume_id, job_id = await _setup()
    url = f"{_path(resume_id, job_id)}/download"
    assert (await client.get(url, params={"format": "docx"})).status_code == 404
    await _generate(client, resume_id, job_id)
    assert (await client.get(url, params={"format": "rtf"})).status_code == 422


# --- export units --------------------------------------------------------------------------------


def test_to_docx_makes_one_paragraph_per_blank_line_block():
    data = export.to_docx("One\n\n\nTwo\nlines\n\nThree", "Title")
    assert [p.text for p in Document(io.BytesIO(data)).paragraphs] == ["One", "Two\nlines", "Three"]


def test_to_pdf_converts_typography_and_survives_unsupported_characters():
    data = export.to_pdf("“Hi” – it’s fine… \U0001f600\n\nBye")
    assert data[:4] == b"%PDF"
    assert export.latin1_safe("“Hi” – — it’s… 中") == '"Hi" - -- it\'s... ?'
