import re
from collections.abc import Callable, Iterator

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect

from conftest import OWNER_EMAIL
from mock_server import MockWorld, access_token

KID_EMAIL = "kid@example.com"


@pytest.fixture
def page_as(browser: Browser, mock_world: MockWorld) -> Iterator[Callable[[str], Page]]:
    contexts = []

    def open_page(email: str) -> Page:
        context = browser.new_context(
            viewport={"width": 1400, "height": 900},
            extra_http_headers={"Cf-Access-Jwt-Assertion": access_token(mock_world.url, email)},
        )
        contexts.append(context)
        return context.new_page()

    yield open_page
    for context in contexts:
        context.close()


def api_as(base_url: str, mock_world: MockWorld, email: str) -> httpx.Client:
    token = access_token(mock_world.url, email)
    return httpx.Client(base_url=base_url, headers={"Cf-Access-Jwt-Assertion": token}, timeout=10)


def test_each_family_member_gets_their_own_account(
    page_as: Callable[[str], Page], access_app_url: str, mock_world: MockWorld
) -> None:
    owner_api = api_as(access_app_url, mock_world, OWNER_EMAIL)
    resume = owner_api.post(
        "/api/resumes",
        data={"label": "Owner CV", "tags": ""},
        files={"file": ("owner.txt", b"Senior C++ low-latency trading engineer", "text/plain")},
    )
    resume.raise_for_status()

    owner = page_as(OWNER_EMAIL)
    owner.goto(access_app_url)
    expect(owner.get_by_test_id("user-email")).to_have_text(OWNER_EMAIL)
    owner.get_by_test_id("open-provider-settings").click()
    expect(owner.get_by_test_id("system-settings")).to_be_visible()
    expect(owner.get_by_test_id("provider-type").locator("option[value='claude_cli']")).to_have_count(1)

    kid = page_as(KID_EMAIL)
    kid.goto(access_app_url)
    expect(kid.get_by_test_id("user-email")).to_have_text(KID_EMAIL)
    expect(kid.get_by_test_id("ai-onboarding")).to_be_visible()
    expect(kid.get_by_test_id("resume-tab")).to_have_count(0)
    kid.get_by_test_id("open-provider-settings").click()
    expect(kid.get_by_text("Your settings")).to_be_visible()
    expect(kid.get_by_test_id("system-settings")).to_have_count(0)
    expect(kid.get_by_test_id("provider-type").locator("option[value='claude_cli']")).to_have_count(0)
    kid.keyboard.press("Escape")

    kid.get_by_role("button", name="Watchlist", exact=True).click()
    kid.get_by_test_id("starter-watchlist-btn").click()
    expect(kid.get_by_test_id("watchlist-empty")).to_have_count(0)
    expect(kid.get_by_text(re.compile("Jane Street"))).to_be_visible()

    kid_api = api_as(access_app_url, mock_world, KID_EMAIL)
    assert kid_api.get(f"/api/resumes/{resume.json()['id']}").status_code == 404
    assert kid_api.get("/api/resumes").json() == []
    assert kid_api.get("/api/admin/settings").status_code == 403
    assert httpx.get(f"{access_app_url}/api/me", timeout=10).status_code == 401
    assert {c["name"] for c in owner_api.get("/api/companies").json()} >= {"Mock HFT", "Mock Fund"}
