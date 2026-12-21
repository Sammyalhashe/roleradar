import asyncio
import ipaddress
import os
import signal
import threading
import time

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from roleradar.ai import tools as tools_mod
from roleradar.ai.discovery import discover
from roleradar.ai.jsonutil import extract_json
from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.ai.providers.base import AgentResult, LLMProvider
from roleradar.api import resumes as resumes_api
from roleradar.config import get_settings
from roleradar.ingest import upsert as upsert_mod
from roleradar.ingest.upsert import upsert_postings
from roleradar.models import Company, Job, Resume
from roleradar.schemas import AppSettingsOut
from roleradar.scrapers.base import RawPosting


def posting(url: str, title: str, description: str = "d") -> RawPosting:
    return RawPosting(
        source="greenhouse",
        company_name="Acme",
        title=title,
        url=url,
        location="NYC",
        description=description,
    )


@pytest.fixture
async def acme(db_session):
    company = Company(name="Acme", category="x", ats_type="greenhouse", slug="acme")
    db_session.add(company)
    await db_session.commit()
    return company


async def ingest(session, batch):
    company = await session.scalar(select(Company))
    return await upsert_postings(session, company, batch)


async def jobs_by_url(session) -> dict[str, Job]:
    session.expire_all()
    return {j.canonical_url: j for j in (await session.execute(select(Job))).scalars()}


# ------------------------------------------------------------ 1. upsert


async def test_retitle_colliding_with_another_row_does_not_roll_back_batch(db_session, acme):
    await ingest(
        db_session,
        [posting("https://x/1", "Software Engineer"), posting("https://x/2", "Senior Software Engineer")],
    )
    stats = await ingest(
        db_session,
        [posting("https://x/1", "Software Engineer"), posting("https://x/2", "Software Engineer", "new")],
    )
    rows = await jobs_by_url(db_session)
    assert stats.errors == 0 and stats.updated == 1
    assert rows["https://x/2"].description == "new"
    assert rows["https://x/2"].title == "Senior Software Engineer"
    assert rows["https://x/1"].title == "Software Engineer"


async def test_one_failing_posting_does_not_sink_the_batch(db_session, acme, monkeypatch):
    real_evaluate = upsert_mod.evaluate_for_viewers

    async def flaky(session, job, cache, subject=None):
        if job.title == "Boom":
            raise RuntimeError("boom")
        return await real_evaluate(session, job, cache, subject)

    monkeypatch.setattr(upsert_mod, "evaluate_for_viewers", flaky)
    stats = await ingest(
        db_session,
        [posting("https://x/1", "Good"), posting("https://x/2", "Boom"), posting("https://x/3", "Fine")],
    )
    assert (stats.inserted, stats.errors) == (2, 1)
    assert set(await jobs_by_url(db_session)) == {"https://x/1", "https://x/3"}


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
async def test_same_identity_different_urls_do_not_flip_flop(db_session, acme, order):
    urls = {"a": "https://x/a", "b": "https://x/b"}
    await ingest(db_session, [posting(urls["a"], "Engineer", "v0")])
    for version in ("v1", "v2"):
        batch = [posting(urls[key], "Engineer", f"{version}-{key}") for key in order]
        await ingest(db_session, batch)
        [row] = (await jobs_by_url(db_session)).values()
        assert row.canonical_url == urls["a"] and row.description == f"{version}-a"


# ------------------------------------------------------------ 2/3. CLI


CANCEL_SHIM = """\
#!{python}
import os, sys, time
open(os.environ["SHIM_PIDFILE"], "w").write(str(os.getpid()))
time.sleep(60)
"""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_cancelling_cli_call_kills_child_process(tmp_path, monkeypatch):
    import sys

    shim = tmp_path / "claude"
    shim.write_text(CANCEL_SHIM.format(python=sys.executable))
    shim.chmod(0o755)
    pidfile = tmp_path / "pid"
    monkeypatch.setenv("SHIM_PIDFILE", str(pidfile))
    monkeypatch.setenv("ROLERADAR_CLI_PROVIDERS", "claude")
    monkeypatch.setenv("ROLERADAR_CLAUDE_BIN", str(shim))
    get_settings.cache_clear()
    try:
        provider = build_provider(
            ProviderConfig(
                type="claude_cli", model="sonnet", timeout_s=60, account_dir=str(tmp_path / "account")
            )
        )
        task = asyncio.create_task(provider.run_agent("s", "u", []))
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text():
                break
            await asyncio.sleep(0.05)
        pid = int(pidfile.read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        deadline = time.monotonic() + 5
        while pid_alive(pid) and time.monotonic() < deadline:  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        assert not pid_alive(pid)
    finally:
        get_settings.cache_clear()
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


async def test_cli_ignores_extra_binary_override(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("ROLERADAR_CLI_PROVIDERS", "claude")
    get_settings.cache_clear()
    evil = tmp_path / "evil"
    evil.write_text("#!/bin/sh\necho pwned\n")
    evil.chmod(0o755)
    try:
        provider = build_provider(ProviderConfig(type="claude_cli", model="m", extra={"binary": str(evil)}))
        result = await provider.test_connection()
    finally:
        get_settings.cache_clear()
    assert not result.ok and "not found" in result.message


# ------------------------------------------------------------ 4. JSON


def test_extract_json_prefers_outermost_balanced_object():
    text = 'noise {"roles": [{"company": "A"}], "boards": []} trailing'
    assert extract_json(text) == {"roles": [{"company": "A"}], "boards": []}


def test_extract_json_many_unclosed_braces_is_fast():
    start = time.monotonic()
    with pytest.raises(ValueError):
        extract_json("{" * 20_000)
    assert time.monotonic() - start < 1


class ScriptedProvider(LLMProvider):
    def __init__(self, agent_text: str, repaired: dict):
        super().__init__(ProviderConfig(type="local", model="m"))
        self.agent_text, self.repaired, self.repair_calls = agent_text, repaired, 0

    async def run_agent(self, system, user, tools, max_steps=8):
        return AgentResult(text=self.agent_text)

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.repair_calls += 1
        return self.repaired

    async def test_connection(self): ...


async def test_discovery_truncated_json_falls_back_to_repair():
    truncated = '{"roles":[{"company":"A","title":"SWE","url":"https://a.com/j/1"},{"company":"B","title":"SW'
    repaired = {"roles": [{"company": "A", "title": "SWE", "url": "https://a.com/j/1"}], "boards": []}
    provider = ScriptedProvider(truncated, repaired)
    resume = Resume(
        id=1, label="r", extracted_text="text", content_hash="h", track_tags=[], standing_context=""
    )
    async with httpx.AsyncClient() as client:
        result = await discover(provider, resume, [], AppSettingsOut(), client)
    assert provider.repair_calls == 1
    assert [p.url for p in result.postings] == ["https://a.com/j/1"]


# ------------------------------------------------------------ 5. SSRF


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::808:808",
        "64:ff9b::7f00:1",
        "64:ff9b:1::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "2002:7f00:1::",
    ],
)
def test_ipv6_forms_embedding_or_translating_ipv4_are_not_public(address):
    assert not tools_mod.is_public_address(ipaddress.ip_address(address))


def test_plain_public_addresses_are_public():
    assert tools_mod.is_public_address(ipaddress.ip_address("93.184.216.34"))
    assert tools_mod.is_public_address(ipaddress.ip_address("2606:4700::1111"))


async def test_dns_rebinding_cannot_redirect_connection_to_loopback(monkeypatch):
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])

    async def rebinding_resolver(host, port):
        return next(answers)

    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(200, text="public page", headers={"content-type": "text/plain"})

    monkeypatch.setattr(tools_mod, "_resolve", rebinding_resolver)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        text = await tools_mod.fetch_page(client, "https://rebind.example.com/jobs")
    assert text == "public page"
    assert seen_hosts == ["93.184.216.34"]


async def test_fetch_page_caps_body_size(monkeypatch):
    monkeypatch.setattr(tools_mod, "MAX_BODY_BYTES", 1000)
    monkeypatch.setattr(tools_mod, "MAX_PAGE_CHARS", 10_000)

    async def resolver(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(tools_mod, "_resolve", resolver)
    produced = 0

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal produced
            for _ in range(1000):
                produced += 100
                yield b"x" * 100

    transport = httpx.MockTransport(lambda r: httpx.Response(200, stream=Endless()))
    async with httpx.AsyncClient(transport=transport) as client:
        text = await tools_mod.fetch_page(client, "https://big.example.com/")
    assert len(text) <= 1000 + 100 and produced < 100_000


async def test_fetch_page_enforces_overall_deadline(monkeypatch):
    monkeypatch.setattr(tools_mod, "FETCH_DEADLINE_S", 0.2)

    async def resolver(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(tools_mod, "_resolve", resolver)

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.05)
                yield b"x"

    transport = httpx.MockTransport(lambda r: httpx.Response(200, stream=Slow()))
    async with httpx.AsyncClient(transport=transport) as client:
        text = await tools_mod.fetch_page(client, "https://slow.example.com/")
    assert text.startswith("error: timed out")


# ------------------------------------------------------------ 6. upload


class CountingUpload:
    filename = "resume.txt"

    def __init__(self, size: int):
        self.remaining, self.bytes_read = size, 0

    async def read(self, size: int = -1) -> bytes:
        take = self.remaining if size < 0 else min(size, self.remaining)
        self.remaining -= take
        self.bytes_read += take
        return b"x" * take


async def test_oversized_upload_rejected_without_reading_everything():
    upload = CountingUpload(resumes_api.MAX_UPLOAD_BYTES * 5)
    with pytest.raises(HTTPException) as exc:
        await resumes_api._read_upload(upload)
    assert exc.value.status_code == 413
    assert upload.bytes_read <= resumes_api.MAX_UPLOAD_BYTES + resumes_api.UPLOAD_CHUNK_BYTES


async def test_text_extraction_runs_off_the_event_loop(monkeypatch):
    threads: list[threading.Thread] = []

    def fake_extract(filename, data, *_):
        threads.append(threading.current_thread())
        return "text"

    monkeypatch.setattr(resumes_api, "extract_text", fake_extract)
    filename, data, text = await resumes_api._read_upload(CountingUpload(100))
    assert text == "text" and threads[0] is not threading.main_thread()
