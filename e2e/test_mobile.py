import time
from collections.abc import Iterator

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect

PHONE_WIDTH = 390
PHONE_HEIGHT = 844


@pytest.fixture
def phone_page(browser: Browser) -> Iterator[Page]:
    context = browser.new_context(
        viewport={"width": PHONE_WIDTH, "height": PHONE_HEIGHT},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
    )
    yield context.new_page()
    context.close()


@pytest.fixture
def seeded_app(api_app_url: str) -> Iterator[tuple[str, int]]:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    resume = api.post(
        "/api/resumes",
        files={"file": ("phone.txt", b"Senior C++ low-latency trading engineer", "text/plain")},
        data={"label": "Phone"},
    )
    resume.raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": False}).raise_for_status()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        run = api.get("/api/sync/latest").json()
        if run and run["status"] != "running":
            break
        time.sleep(0.3)
    else:
        raise TimeoutError("sync did not finish")
    yield api_app_url, resume.json()["id"]


def show_all_jobs(page: Page) -> None:
    page.get_by_test_id("view-all").tap()
    expect(page.get_by_test_id("view-all")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("job-row").first).to_be_visible()


def first_job_id(page: Page) -> str:
    return page.get_by_test_id("job-row").first.get_attribute("data-job-id")


def test_phone_layout_has_no_sideways_scroll_and_lists_cards(
    phone_page: Page, seeded_app: tuple[str, int]
) -> None:
    phone_page.goto(seeded_app[0])
    show_all_jobs(phone_page)

    assert phone_page.evaluate("document.documentElement.scrollWidth") == PHONE_WIDTH
    assert phone_page.locator("table").count() == 0


def test_matches_all_toggle_and_count_line_work_on_phones(
    phone_page: Page, seeded_app: tuple[str, int]
) -> None:
    phone_page.goto(seeded_app[0])
    expect(phone_page.get_by_test_id("view-matches")).to_have_attribute("aria-pressed", "true")
    expect(phone_page.get_by_test_id("job-row")).to_have_count(0)
    expect(phone_page.get_by_test_id("job-count")).to_contain_text("0 matches · 0 of")

    show_all_jobs(phone_page)
    expect(phone_page.get_by_test_id("job-count")).to_contain_text("jobs · 0 of")
    assert phone_page.evaluate("document.documentElement.scrollWidth") == PHONE_WIDTH


def test_quick_save_marks_the_job_saved(phone_page: Page, seeded_app: tuple[str, int]) -> None:
    phone_page.goto(seeded_app[0])
    show_all_jobs(phone_page)
    job_id = first_job_id(phone_page)
    card = phone_page.locator(f'[data-testid="job-row"][data-job-id="{job_id}"]')

    card.get_by_test_id("job-card-save").tap()
    expect(card.get_by_test_id("job-card-save")).to_have_attribute("aria-pressed", "true")

    card.get_by_test_id("job-title").tap()
    expect(phone_page.get_by_test_id("job-status-saved")).to_have_attribute("aria-pressed", "true")


def test_filters_panel_filters_the_list(phone_page: Page, seeded_app: tuple[str, int]) -> None:
    base_url, resume_id = seeded_app
    phone_page.goto(base_url)
    show_all_jobs(phone_page)
    job_id = first_job_id(phone_page)
    httpx.put(
        f"{base_url}/api/resumes/{resume_id}/jobs/{job_id}/status", json={"status": "saved"}, timeout=10
    ).raise_for_status()
    phone_page.reload()

    expect(phone_page.get_by_test_id("filter-status-saved")).to_be_hidden()
    phone_page.get_by_test_id("filters-toggle").tap()
    phone_page.get_by_test_id("filter-status-saved").check()

    expect(phone_page.get_by_test_id("job-row")).to_have_count(1)
    expect(phone_page.get_by_test_id("filters-toggle")).to_contain_text("(1)")


def test_back_gesture_closes_the_drawer(phone_page: Page, seeded_app: tuple[str, int]) -> None:
    phone_page.goto(seeded_app[0])
    show_all_jobs(phone_page)
    phone_page.get_by_test_id("job-title").first.tap()
    expect(phone_page.get_by_test_id("job-drawer")).to_be_visible()

    phone_page.go_back()
    expect(phone_page.get_by_test_id("job-drawer")).to_have_count(0)
    expect(phone_page.get_by_test_id("job-row").first).to_be_visible()


def test_menu_opens_ai_settings_inside_the_viewport(phone_page: Page, api_app_url: str) -> None:
    phone_page.goto(api_app_url)
    phone_page.get_by_test_id("topbar-menu-btn").tap()
    phone_page.get_by_test_id("open-provider-settings").tap()

    close = phone_page.get_by_test_id("provider-modal-close")
    expect(close).to_be_visible()
    box = close.bounding_box()
    assert box is not None
    assert 0 <= box["x"] and box["x"] + box["width"] <= PHONE_WIDTH
    assert 0 <= box["y"] and box["y"] + box["height"] <= PHONE_HEIGHT


def test_plus_button_opens_the_upload_modal(phone_page: Page, api_app_url: str) -> None:
    phone_page.goto(api_app_url)
    phone_page.get_by_test_id("upload-resume-btn").tap()

    expect(phone_page.get_by_role("dialog", name="Upload resume")).to_be_visible()
