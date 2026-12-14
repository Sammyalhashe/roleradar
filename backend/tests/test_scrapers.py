import json
from pathlib import Path

import httpx
import pytest
import respx

from roleradar.scrapers import CompanyRef, get_connector
from roleradar.scrapers.generic import GenericConnector

ATS = Path(__file__).parent / "fixtures" / "ats"


def load(name: str) -> str:
    return (ATS / name).read_text()


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


def ref(ats: str, slug: str | None = "acme", url: str | None = None, name: str = "Acme") -> CompanyRef:
    return CompanyRef(1, name, ats, slug, url)


@respx.mock
async def test_greenhouse_fetch_unescapes_content(client):
    route = respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(
        json=json.loads(load("greenhouse_jobs.json"))
    )
    postings = await get_connector("greenhouse").fetch(client, ref("greenhouse"))
    assert route.calls.last.request.url.params["content"] == "true"
    first = postings[0]
    assert first.title.startswith("Senior C++ Engineer")
    assert first.location == "New York, NY"
    assert first.description.startswith("<p>Build our <strong>C++20</strong>")
    assert first.salary_text == "$200,000 - $250,000"
    assert first.posted_at is not None
    assert first.external_id == "4001"


@respx.mock
async def test_greenhouse_probe_404_and_empty(client):
    respx.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").respond(404, json={"error": "x"})
    respx.get("https://boards-api.greenhouse.io/v1/boards/empty/jobs").respond(json={"jobs": []})
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(
        json=json.loads(load("greenhouse_jobs.json"))
    )
    connector = get_connector("greenhouse")
    assert not (await connector.probe(client, "nope")).ok
    assert not (await connector.probe(client, "empty")).ok
    result = await connector.probe(client, "acme")
    assert result.ok and result.job_count == 2


@respx.mock
async def test_ashby_fetch(client):
    route = respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(
        json=json.loads(load("ashby_board.json"))
    )
    postings = await get_connector("ashby").fetch(client, ref("ashby"))
    assert route.calls.last.request.url.params["includeCompensation"] == "true"
    assert [p.title for p in postings] == ["Staff Software Engineer, Infrastructure", "Research Engineer"]
    assert postings[0].salary_text.startswith("$220K")
    assert postings[0].workplace_type == "Hybrid"
    assert postings[1].workplace_type == "Remote"


@respx.mock
async def test_ashby_probe_404(client):
    respx.get("https://api.ashbyhq.com/posting-api/job-board/nope").respond(404)
    assert not (await get_connector("ashby").probe(client, "nope")).ok


@respx.mock
async def test_lever_fetch_salary_and_description(client):
    respx.get("https://api.lever.co/v0/postings/acme").respond(json=json.loads(load("lever_postings.json")))
    postings = await get_connector("lever").fetch(client, ref("lever"))
    first, hourly = postings
    assert first.location == "San Francisco, CA"
    assert (first.salary_min, first.salary_max) == (180000, 220000)
    assert "5+ years Rust" in first.description
    assert first.posted_at is not None
    assert (hourly.salary_min, hourly.salary_max) == (None, None)


@respx.mock
async def test_lever_probe_404(client):
    respx.get("https://api.lever.co/v0/postings/nope").respond(404, json={"ok": False})
    assert not (await get_connector("lever").probe(client, "nope")).ok


@respx.mock
async def test_hn_picks_hiring_thread_and_filters_keywords(client):
    respx.get("https://hn.algolia.com/api/v1/search_by_date").respond(json=json.loads(load("hn_search.json")))
    items = respx.get("https://hn.algolia.com/api/v1/items/900002").respond(
        json=json.loads(load("hn_item.json"))
    )
    company = ref("hn", "c++,rust,systems,low latency,infra", name="HN")
    postings = await get_connector("hn").fetch(client, company)
    assert items.called
    assert [p.company_name for p in postings] == ["Acme Trading", "Rustly"]
    acme = postings[0]
    assert acme.title == "Senior C++ Engineer"
    assert acme.location == "New York, NY"
    assert acme.url == "https://news.ycombinator.com/item?id=901"
    assert "https://acme.example/jobs" in acme.description
    assert postings[1].title == "Staff Infra Engineer"


@respx.mock
async def test_hn_without_keywords_keeps_all_headered_comments(client):
    respx.get("https://hn.algolia.com/api/v1/search_by_date").respond(json=json.loads(load("hn_search.json")))
    respx.get("https://hn.algolia.com/api/v1/items/900002").respond(json=json.loads(load("hn_item.json")))
    postings = await get_connector("hn").fetch(client, ref("hn", "", name="HN"))
    assert len(postings) == 3


@respx.mock
async def test_builtin_prefers_json_ld(client):
    route = respx.get("https://builtin.com/jobs").respond(text=load("builtin_search.html"))
    company = ref("builtin", None, "https://builtin.com/jobs?city=New+York&search=rust", "BuiltInNYC")
    postings = await get_connector("builtin").fetch(client, company)
    assert route.calls.last.request.url.params["search"] == "rust"
    assert len(postings) == 1
    posting = postings[0]
    assert posting.company_name == "Gadget Labs"
    assert posting.location == "New York, NY, USA"
    assert "<p>" in posting.description


@respx.mock
async def test_builtin_falls_back_to_cards(client):
    respx.get("https://builtin.com/jobs").respond(text=load("builtin_cards.html"))
    respx.get("https://builtin.com/job/staff-c-engineer/222").respond(404)
    company = ref("builtin", None, "https://builtin.com/jobs?search=c%2B%2B", "BuiltInNYC")
    postings = await get_connector("builtin").fetch(client, company)
    assert postings[0].title == "Staff C++ Engineer"
    assert postings[0].company_name == "Foo Systems"
    assert postings[0].url == "https://builtin.com/job/staff-c-engineer/222"


@respx.mock
async def test_generic_json_endpoint(client):
    respx.get("https://careers.example.com/api").respond(
        text=load("generic_jobs.json"), headers={"content-type": "application/json"}
    )
    postings = await get_connector("custom").fetch(
        client, ref("custom", None, "https://careers.example.com/api")
    )
    assert [p.title for p in postings] == ["Compiler Engineer", "Kernel Engineer"]
    assert postings[1].url == "https://careers.example.com/p/8"
    assert postings[1].location == "Remote"


@respx.mock
async def test_generic_json_ld_graph(client):
    respx.get("https://quant.example.com/careers").respond(text=load("generic_jsonld.html"))
    connector = GenericConnector(use_playwright=False)
    postings = await connector.fetch(client, ref("custom", None, "https://quant.example.com/careers"))
    assert len(postings) == 1
    posting = postings[0]
    assert posting.url == "https://quant.example.com/careers/quant-dev"
    assert (posting.salary_min, posting.salary_max) == (250000, 350000)
    assert posting.workplace_type == "remote"


@respx.mock
async def test_generic_rss(client):
    respx.get("https://careers.example.com/feed").respond(
        text=load("jobs.rss"), headers={"content-type": "application/rss+xml"}
    )
    postings = await get_connector("custom").fetch(
        client, ref("custom", None, "https://careers.example.com/feed")
    )
    assert [p.title for p in postings] == ["Platform Engineer", "Backend Developer"]
    assert "Kafka" in postings[0].description


@respx.mock
async def test_generic_playwright_only_when_cheaper_methods_fail(client):
    respx.get("https://js.example.com/careers").respond(text="<html><body><div id='app'></div></body></html>")
    rendered_urls = []

    async def fake_render(url: str) -> str:
        rendered_urls.append(url)
        return load("generic_rendered.html")

    connector = GenericConnector(use_playwright=True, renderer=fake_render)
    postings = await connector.fetch(client, ref("custom", None, "https://js.example.com/careers"))
    assert rendered_urls == ["https://js.example.com/careers"]
    assert [p.title for p in postings] == ["Low Latency Engineer", "Site Reliability Engineer"]

    respx.get("https://quant.example.com/careers").respond(text=load("generic_jsonld.html"))
    await connector.fetch(client, ref("custom", None, "https://quant.example.com/careers"))
    assert len(rendered_urls) == 1


@respx.mock
async def test_generic_playwright_disabled(client):
    respx.get("https://js.example.com/careers").respond(text="<html></html>")

    async def boom(url: str) -> str:
        raise AssertionError("must not render")

    connector = GenericConnector(use_playwright=False, renderer=boom)
    assert await connector.fetch(client, ref("custom", None, "https://js.example.com/careers")) == []


def test_unknown_connector():
    with pytest.raises(ValueError):
        get_connector("workday")


def _detail_page(description: str) -> str:
    posting = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Staff C++ Engineer",
        "description": description,
        "hiringOrganization": {"@type": "Organization", "name": "Foo Systems"},
    }
    return f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script></head></html>'


@respx.mock
async def test_builtin_fills_card_descriptions_from_detail_pages(client):
    respx.get("https://builtin.com/jobs").respond(text=load("builtin_cards.html"))
    respx.get("https://builtin.com/job/staff-c-engineer/222").respond(
        text=_detail_page("&lt;p&gt;Own the matching engine.&lt;/p&gt;")
    )
    company = ref("builtin", None, "https://builtin.com/jobs?search=c%2B%2B", "BuiltInNYC")
    postings = await get_connector("builtin").fetch(client, company)
    assert postings[0].company_name == "Foo Systems"
    assert postings[0].description == "<p>Own the matching engine.</p>"
    assert postings[0].description_is_html


@respx.mock
async def test_builtin_detail_failure_keeps_the_card_posting(client, caplog):
    respx.get("https://builtin.com/jobs").respond(text=load("builtin_cards.html"))
    respx.get("https://builtin.com/job/staff-c-engineer/222").respond(404)
    company = ref("builtin", None, "https://builtin.com/jobs?search=c%2B%2B", "BuiltInNYC")
    with caplog.at_level("INFO", logger="roleradar.scrapers"):
        postings = await get_connector("builtin").fetch(client, company)
    assert [p.title for p in postings] == ["Staff C++ Engineer"]
    assert postings[0].description == ""
    assert "builtin detail page failed url=https://builtin.com/job/staff-c-engineer/222: 404" in caplog.text
    assert "builtin BuiltInNYC: 1 cards, 0 descriptions fetched, 1 failed" in caplog.text
