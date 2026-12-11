import httpx
import pytest
import respx

from roleradar.config import get_settings
from roleradar.prep.leetcode import TOP_N, company_problems, name_candidates

LIQUIDSLR = "https://raw.example/liquidslr"
SNEHASISHROY = "https://raw.example/snehasishroy"


@pytest.fixture(autouse=True)
def dataset_bases(monkeypatch):
    monkeypatch.setenv("ROLERADAR_LEETCODE_LIQUIDSLR_BASE", LIQUIDSLR)
    monkeypatch.setenv("ROLERADAR_LEETCODE_SNEHASISHROY_BASE", SNEHASISHROY)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def liquidslr_csv(*rows: tuple[str, str, float, str, str]) -> str:
    lines = ["Difficulty,Title,Frequency,Acceptance Rate,Link,Topics"]
    lines += [
        f'{d},{t},{f},0.5,https://leetcode.com/problems/{slug},"{topics}"' for d, t, f, slug, topics in rows
    ]
    return "\n".join(lines)


def snehasishroy_csv(*rows: tuple[str, str, str]) -> str:
    lines = ["ID,URL,Title,Difficulty,Acceptance %,Frequency %"]
    lines += [f"1,https://leetcode.com/problems/{slug}/,{t},{d},50.0%,{f}%" for t, slug, d, f in rows]
    return "\n".join(lines)


def test_name_candidates_strip_suffixes_and_add_aliases():
    assert name_candidates("Hudson River Trading") == ["Hudson River Trading", "hrt"]
    assert name_candidates("Acme Corp.") == ["Acme Corp.", "Acme"]
    assert name_candidates("Monad (Category Labs)") == ["Monad"]


async def test_alias_fallback_merges_both_datasets_by_problem_url():
    with respx.mock(assert_all_called=False) as web:
        web.get(f"{LIQUIDSLR}/Hudson%20River%20Trading/5.%20All.csv").respond(
            200,
            text=liquidslr_csv(
                ("HARD", "Add Edges", 90.0, "add-edges", "Graph, Hash Table"),
                ("EASY", "Two Sum", 40.0, "two-sum", "Array"),
            ),
        )
        web.get(f"{SNEHASISHROY}/hudson-river-trading/all.csv").respond(404)
        web.get(f"{SNEHASISHROY}/hrt/all.csv").respond(
            200,
            text=snehasishroy_csv(
                ("Add Edges", "add-edges", "Hard", "100.0"), ("LRU Cache", "lru-cache", "Medium", "70.0")
            ),
        )
        async with httpx.AsyncClient() as client:
            problems = await company_problems(client, "Hudson River Trading")

    assert [p["title"] for p in problems] == ["Add Edges", "LRU Cache", "Two Sum"]
    add_edges = problems[0]
    assert add_edges["frequency"] == 100.0
    assert add_edges["difficulty"] == "Hard"
    assert add_edges["topics"] == ["Graph", "Hash Table"]
    assert add_edges["sources"] == ["liquidslr", "snehasishroy"]
    assert set(add_edges) == {"title", "url", "difficulty", "frequency", "topics", "sources"}


async def test_unknown_company_returns_empty_and_list_is_capped():
    many = [("MEDIUM", f"Problem {i}", float(i), f"p-{i}", "Array") for i in range(40)]
    with respx.mock(assert_all_called=False) as web:
        web.get(url__startswith=f"{LIQUIDSLR}/Big").respond(200, text=liquidslr_csv(*many))
        web.get(url__startswith=LIQUIDSLR).respond(404)
        web.get(url__startswith=SNEHASISHROY).respond(404)
        async with httpx.AsyncClient() as client:
            assert await company_problems(client, "Nobody Inc") == []
            capped = await company_problems(client, "Big")
    assert len(capped) == TOP_N
    assert capped[0]["title"] == "Problem 39"


async def test_server_error_is_raised_not_treated_as_missing():
    with respx.mock(assert_all_called=False) as web:
        web.get(url__startswith=LIQUIDSLR).respond(500)
        async with httpx.AsyncClient() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await company_problems(client, "Jane Street")
