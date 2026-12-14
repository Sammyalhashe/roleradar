import json

import httpx
import pytest

import roleradar.scrapers
from mock_llm.server import MockLLM, chat_response, chat_tool_call
from roleradar.ai import tools as tools_mod
from roleradar.ai.discovery import DISCOVERY_SOURCE, DiscoveryResult, discover
from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.ai.providers.base import AgentResult, LLMProvider
from roleradar.ai.tools import MAX_PAGE_CHARS, build_tools, fetch_page, query_hn_jobs, searxng_search
from roleradar.models import Company, Resume, VerifyStatus
from roleradar.schemas import AppSettingsOut
from roleradar.scrapers.base import ProbeResult, RawPosting


@pytest.fixture(scope="module")
def web_server():
    with MockLLM.running() as server:
        yield server


@pytest.fixture
def web(web_server):
    web_server.reset()
    return web_server


@pytest.fixture
def connectors(monkeypatch):
    calls: list[tuple] = []

    class Fake:
        def __init__(self, ats_type):
            self.ats_type = ats_type

        async def probe(self, client, slug):
            calls.append(("probe", self.ats_type, slug))
            return ProbeResult(ok=slug == "acme", job_count=12 if slug == "acme" else 0, message="")

        async def fetch(self, client, company):
            calls.append(("fetch", self.ats_type, company.ats_type))
            return [
                RawPosting(
                    "hn",
                    "Jump Trading",
                    "C++ Low Latency Engineer",
                    "https://news.ycombinator.com/item?id=1",
                    location="NYC",
                    description="lock-free C++ market data",
                ),
                RawPosting(
                    "hn", "Pastry Co", "Baker", "https://news.ycombinator.com/item?id=2", description="bread"
                ),
                RawPosting(
                    "hn",
                    "Vector DB",
                    "Rust Engineer",
                    "https://news.ycombinator.com/item?id=3",
                    description="C++ welcome, low latency storage",
                ),
            ]

    monkeypatch.setattr(roleradar.scrapers, "get_connector", Fake)
    return calls


def make_resume() -> Resume:
    return Resume(
        id=7,
        label="Trading & Low-Latency",
        extracted_text="C++20 lock-free pub/sub, std::atomic<T>",
        content_hash="r" * 64,
        track_tags=["trading", "hft"],
        standing_context="NYC, $250k cash",
    )


def make_companies() -> list[Company]:
    return [
        Company(
            name="Acme Capital",
            category="Trading",
            ats_type="greenhouse",
            slug="acmecap",
            verify_status=VerifyStatus.needs_discovery,
        ),
        Company(
            name="Jane Street",
            category="Trading",
            ats_type="greenhouse",
            slug="janestreet",
            verify_status=VerifyStatus.ok,
        ),
    ]


# ---------------------------------------------------------------- tools


async def test_fetch_page_blocks_private_and_non_http_targets(web):
    async with httpx.AsyncClient() as client:
        assert (await fetch_page(client, f"{web.url}/careers")).startswith("error: blocked URL")
        assert (await fetch_page(client, "http://localhost:1/x")).startswith("error: blocked URL")
        assert (await fetch_page(client, "http://169.254.169.254/latest/meta-data")).startswith(
            "error: blocked"
        )
        assert (await fetch_page(client, "file:///etc/passwd")).startswith("error: blocked URL")
        assert (await fetch_page(client, "ftp://example.com/x")).startswith("error: blocked URL")
    assert web.requests == []


async def test_fetch_page_extracts_text_and_truncates(web):
    html = (
        "<html><head><script>evil()</script><style>p{}</style></head><body><h1>Careers</h1>"
        "<p>Senior C++ Engineer &amp; std::atomic&lt;T&gt;</p>" + "<p>x</p>" * 10_000 + "</body></html>"
    )
    web.queue("GET", "/careers", html, content_type="text/html")
    host_port = ("127.0.0.1", int(web.url.rsplit(":", 1)[1]))
    async with httpx.AsyncClient() as client:
        text = await fetch_page(client, f"{web.url}/careers", allowed={host_port})
        assert text.startswith("Careers\nSenior C++ Engineer & std::atomic<T>")
        assert "evil" not in text and "p{}" not in text
        assert len(text) < MAX_PAGE_CHARS + 100 and "truncated" in text

        web.queue("GET", "/gone", "missing", status=404)
        assert (
            await fetch_page(client, f"{web.url}/gone", allowed={host_port})
            == f"error: HTTP 404 fetching {web.url}/gone"
        )


async def test_fetch_page_redirect_to_private_target_is_blocked(monkeypatch):
    async def resolve(url, allowed=frozenset()):
        if "internal" in url:
            raise tools_mod.BlockedURLError("internal resolves to 10.0.0.5")

    monkeypatch.setattr(tools_mod, "ensure_public_url", resolve)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"location": "http://internal/admin"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        assert "10.0.0.5" in await fetch_page(client, "https://public.example.com/jobs")


async def test_probe_and_hn_tools_use_connectors(connectors):
    async with httpx.AsyncClient() as client:
        by_name = {t.name: t for t in build_tools(client, AppSettingsOut())}
        assert set(by_name) == {"probe_ats_board", "fetch_page", "query_hn_jobs"}
        probe = json.loads(await by_name["probe_ats_board"].handler(provider="Greenhouse", slug=" acme "))
        assert probe == {
            "provider": "greenhouse",
            "slug": " acme ",
            "ok": True,
            "job_count": 12,
            "message": "",
        }
        assert (await by_name["probe_ats_board"].handler(provider="workday", slug="x")).startswith("error")
        hn = await query_hn_jobs(client, "c++ low latency")
    assert ("probe", "greenhouse", "acme") in connectors and ("fetch", "hn", "hn") in connectors
    lines = [line for line in hn.splitlines() if line.startswith("- ")]
    assert lines[0].startswith("- Jump Trading | C++ Low Latency Engineer | NYC")
    assert len(lines) == 2 and "Baker" not in hn


async def test_searxng_tool_registered_only_when_configured(web):
    web.queue(
        "GET",
        "/search",
        {"results": [{"title": "Acme jobs", "url": "https://acme.dev/jobs", "content": "C++"}]},
    )
    settings = AppSettingsOut(searxng_url=f"{web.url}/")
    async with httpx.AsyncClient() as client:
        tools = {t.name: t for t in build_tools(client, settings)}
        result = await tools["searxng_search"].handler(query="acme careers c++")
        page = await tools["fetch_page"].handler(url=f"{web.url}/search?q=x")
    assert result == "- Acme jobs | https://acme.dev/jobs\n  C++"
    req = web.requests[0]
    assert req.path == "/search" and req.query == {"q": "acme careers c++", "format": "json"}
    assert not page.startswith("error: blocked"), (
        "configured SearXNG host is exempt from the private-net block"
    )
    async with httpx.AsyncClient() as client:
        assert await searxng_search(client, web.url, "q") == "error: SearXNG returned HTTP 599"


# ---------------------------------------------------------------- discover()


FINAL_JSON = {
    "roles": [
        {
            "company": "Acme Capital",
            "title": "Senior C++ Engineer",
            "url": "https://boards.greenhouse.io/acme/1",
            "location": "NYC",
            "why": "lock-free market data",
        },
        {"company": "Acme Capital", "title": "Dup", "url": "https://boards.greenhouse.io/acme/1"},
        {"company": "", "title": "No company", "url": "https://x.dev/1"},
        {"company": "Nope", "title": "Bad URL", "url": "javascript:alert(1)"},
        "not a dict",
    ],
    "boards": [
        {
            "name": "Acme Capital",
            "category": "Trading",
            "ats_type": "greenhouse",
            "slug": "acme",
            "careers_url": None,
        },
        {"name": "Jane Street", "ats_type": "greenhouse", "slug": "janestreet"},
        {
            "name": "HRT",
            "category": "Trading",
            "ats_type": "workday",
            "careers_url": "https://hudsonrivertrading.com/careers",
        },
        {"name": "No Slug", "ats_type": "ashby", "slug": ""},
        {"name": "", "ats_type": "lever", "slug": "x"},
    ],
}


async def test_discover_runs_tool_loop_and_drops_malformed(web, connectors):
    web.queue(
        "POST",
        "/v1/chat/completions",
        chat_response(
            None, [chat_tool_call("c1", "probe_ats_board", {"provider": "greenhouse", "slug": "acme"})]
        ),
    )
    web.queue("POST", "/v1/chat/completions", chat_response("```json\n" + json.dumps(FINAL_JSON) + "\n```"))
    provider = build_provider(ProviderConfig(type="local", model="m", base_url=f"{web.url}/v1"))

    async with httpx.AsyncClient() as client:
        result = await discover(provider, make_resume(), make_companies(), AppSettingsOut(), client)

    assert isinstance(result, DiscoveryResult)
    [posting] = result.postings
    assert posting.source == DISCOVERY_SOURCE == "ai_discovery"
    assert (posting.company_name, posting.title, posting.location) == (
        "Acme Capital",
        "Senior C++ Engineer",
        "NYC",
    )
    assert posting.extra == {"why": "lock-free market data", "discovered_for_resume_id": 7}
    assert result.board_suggestions == [
        {
            "name": "Acme Capital",
            "category": "Trading",
            "ats_type": "greenhouse",
            "slug": "acme",
            "careers_url": None,
        },
        {
            "name": "HRT",
            "category": "Trading",
            "ats_type": "custom",
            "slug": None,
            "careers_url": "https://hudsonrivertrading.com/careers",
        },
    ]
    prompt = web.requests[0].json["messages"][1]["content"]
    for expected in [
        "Trading & Low-Latency",
        "trading, hft",
        "NYC, $250k cash",
        "Acme Capital",
        "std::atomic<T>",
    ]:
        assert expected in prompt
    assert ("probe", "greenhouse", "acme") in connectors
    assert json.loads(web.requests[1].json["messages"][3]["content"])["ok"] is True


class ScriptedProvider(LLMProvider):
    def __init__(self, agent_text: str, repaired: dict):
        super().__init__(ProviderConfig(type="local", model="m"))
        self.agent_text, self.repaired, self.json_calls, self.search_flags = agent_text, repaired, [], []

    async def test_connection(self):
        raise NotImplementedError

    async def complete_json(self, system, user, json_schema, web_search=False):
        self.json_calls.append(user)
        self.search_flags.append(web_search)
        return self.repaired

    async def run_agent(self, system, user, tools, max_steps=8):
        return AgentResult(text=self.agent_text)


async def test_discover_converts_prose_answer_via_complete_json():
    repaired = {"roles": [{"company": "B", "title": "Eng", "url": "https://b.dev/jobs/1"}], "boards": []}
    provider = ScriptedProvider("I found B hiring an Eng at https://b.dev/jobs/1", repaired)
    async with httpx.AsyncClient() as client:
        result = await discover(provider, make_resume(), [], AppSettingsOut(), client)
    assert provider.json_calls == ["I found B hiring an Eng at https://b.dev/jobs/1"]
    assert provider.search_flags == [True]
    assert [p.url for p in result.postings] == ["https://b.dev/jobs/1"] and result.board_suggestions == []
