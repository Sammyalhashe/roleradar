import io
import json
import re
import time
from pathlib import Path

import httpx
from playwright.sync_api import Locator, Page, expect
from pypdf import PdfReader

from mock_server import (
    API_KEY,
    APPLY_KIT_ESSAY,
    CONTACT_MESSAGE,
    CONTACT_NAME,
    CONTACT_TITLE,
    COVER_LETTER_TEXT,
    DISCOVERED_TITLE,
    MODEL,
    PREFERENCES_NOTE,
    PREP_CONCEPT,
    PREP_FOCUS_ACTION,
    PREP_QUESTION,
    MockWorld,
)

TRADING_LABEL = "Low-Latency Trading"
CRYPTO_LABEL = "Crypto Infra"
TRADING_TOP_TITLE = "Senior C++ Low-Latency Trading Engineer"
CRYPTO_TOP_TITLE = "Senior Rust Engineer, Solana Validator"
INTERN_TITLE = "Software Engineer Intern"
TRADING_RESUME = (
    "# Alex Trader\n\nSenior C++ engineer building low-latency trading systems.\n\n"
    "- C++20/23 lock-free queues and kernel bypass networking\n"
    "- Market data feed handlers with microsecond latency\n"
)
CRYPTO_RESUME = (
    "Sam Chain\n\nBlockchain infrastructure engineer.\n"
    "Rust, Solana validator internals, consensus protocols, crypto and DeFi infrastructure.\n"
)
SYNC_TIMEOUT_MS = 60_000


def tab(page: Page, label: str) -> Locator:
    return page.get_by_test_id("resume-tab").filter(has_text=label)


def select_tab(page: Page, label: str) -> None:
    tab(page, label).click()
    expect(tab(page, label)).to_have_attribute("aria-selected", "true")


def job_titles(page: Page) -> list[str]:
    return page.get_by_test_id("job-title").all_inner_texts()


def show_all_jobs(page: Page, expected_rows: int) -> None:
    page.get_by_test_id("view-all").click()
    expect(page.get_by_test_id("view-all")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("job-row")).to_have_count(expected_rows)


def api_job_total(base_url: str, label: str, **params: str) -> int:
    resumes = httpx.get(f"{base_url}/api/resumes", timeout=10).json()
    resume_id = next(r["id"] for r in resumes if r["label"] == label)
    return httpx.get(f"{base_url}/api/resumes/{resume_id}/jobs", params=params, timeout=10).json()["total"]


def configure_local_provider(page: Page, mock_url: str) -> None:
    page.get_by_test_id("onboarding-setup-btn").click()
    page.get_by_test_id("provider-type").select_option("venice")
    expect(page.get_by_test_id("provider-model")).to_have_value("claude-sonnet-5-5")
    page.get_by_test_id("provider-type").select_option("local")
    expect(page.get_by_test_id("provider-model")).to_have_value("")
    page.get_by_test_id("provider-name").fill("E2E Mock")
    page.get_by_test_id("provider-base-url").fill(f"{mock_url}/v1")
    page.get_by_test_id("provider-model").fill(MODEL)
    result = page.get_by_test_id("provider-test-result")

    page.get_by_test_id("provider-api-key").fill("wrong-key")
    page.get_by_test_id("provider-test-btn").click()
    expect(result).to_contain_text("Failed")
    expect(result).to_contain_text("401")

    page.get_by_test_id("provider-api-key").fill(API_KEY)
    page.get_by_test_id("provider-test-btn").click()
    expect(result).to_contain_text("Connected (OK)")

    page.get_by_test_id("provider-save-btn").click()
    page.get_by_test_id("provider-modal-close").click()
    expect(page.get_by_test_id("ai-onboarding")).to_have_count(0)


def upload_resume(page: Page, path: Path, label: str, tags: str) -> None:
    page.get_by_test_id("upload-resume-btn").click()
    page.get_by_test_id("resume-file-input").set_input_files(str(path))
    page.get_by_test_id("resume-label-input").fill(label)
    page.get_by_test_id("resume-tags-input").fill(tags)
    page.get_by_test_id("resume-upload-submit").click()
    expect(tab(page, label)).to_have_attribute("aria-selected", "true")


def open_first_job(page: Page) -> str:
    row = page.get_by_test_id("job-row").first
    title = row.get_by_test_id("job-title").inner_text()
    row.click()
    expect(page.get_by_test_id("job-drawer")).to_be_visible()
    return title


def close_drawer(page: Page) -> None:
    page.get_by_test_id("job-drawer-close").click()
    expect(page.get_by_test_id("job-drawer")).to_have_count(0)


def test_two_resumes_rank_independently_and_state_persists(
    page: Page, app_url: str, mock_world: MockWorld, tmp_path: Path, artifacts_dir: Path
) -> None:
    trading_file, crypto_file = tmp_path / "trading.md", tmp_path / "crypto.txt"
    trading_file.write_text(TRADING_RESUME)
    crypto_file.write_text(CRYPTO_RESUME)

    page.goto(app_url)
    expect(page.get_by_test_id("ai-onboarding")).to_be_visible()

    configure_local_provider(page, mock_world.url)
    upload_resume(page, trading_file, TRADING_LABEL, "trading, c++")
    upload_resume(page, crypto_file, CRYPTO_LABEL, "crypto, rust")

    page.get_by_test_id("sync-btn").click()
    expect(page.get_by_test_id("sync-status")).to_have_text(re.compile("^done"), timeout=SYNC_TIMEOUT_MS)

    select_tab(page, TRADING_LABEL)
    expect(page.get_by_test_id("job-title").first).to_have_text(TRADING_TOP_TITLE)
    all_trading = api_job_total(app_url, TRADING_LABEL)
    matching_trading = api_job_total(app_url, TRADING_LABEL, matches_only="true")
    assert matching_trading < all_trading
    expect(page.get_by_test_id("job-row")).to_have_count(matching_trading)
    expect(page.get_by_test_id("job-verdict").filter(has_text=re.compile("^Skip$"))).to_have_count(0)
    expect(page.get_by_test_id("job-count")).to_contain_text(f"{matching_trading} matches")
    show_all_jobs(page, all_trading)
    expect(page.get_by_test_id("job-verdict").filter(has_text=re.compile("^Skip$")).first).to_be_visible()
    expect(page.get_by_test_id("job-count")).to_contain_text(f"{all_trading} jobs")
    trading_titles = job_titles(page)
    assert trading_titles[0] == TRADING_TOP_TITLE
    assert INTERN_TITLE not in trading_titles
    assert DISCOVERED_TITLE in trading_titles
    page.screenshot(path=artifacts_dir / "tab-low-latency-trading.png")
    assert open_first_job(page) == TRADING_TOP_TITLE
    expect(page.get_by_test_id("job-why-fits")).to_contain_text(TRADING_LABEL)
    expect(page.get_by_test_id("job-comp-check")).to_contain_text(TRADING_TOP_TITLE)
    expect(page.get_by_test_id("job-buzzwords")).to_contain_text("fast-paced")
    expect(page.get_by_test_id("job-apply-link")).to_have_attribute("href", re.compile("greenhouse"))
    page.get_by_test_id("job-status-saved").click()
    expect(page.get_by_test_id("job-status-saved")).to_have_attribute("aria-pressed", "true")
    close_drawer(page)

    select_tab(page, CRYPTO_LABEL)
    expect(page.get_by_test_id("job-title").first).to_have_text(CRYPTO_TOP_TITLE)
    show_all_jobs(page, api_job_total(app_url, CRYPTO_LABEL))
    crypto_titles = job_titles(page)
    assert crypto_titles[0] == CRYPTO_TOP_TITLE
    assert crypto_titles != trading_titles
    assert sorted(crypto_titles) == sorted(trading_titles)
    assert INTERN_TITLE not in crypto_titles
    page.screenshot(path=artifacts_dir / "tab-crypto-infra.png")
    assert open_first_job(page) == CRYPTO_TOP_TITLE
    expect(page.get_by_test_id("job-why-fits")).to_contain_text(CRYPTO_LABEL)
    expect(page.get_by_test_id("job-why-fits")).not_to_contain_text(TRADING_LABEL)
    close_drawer(page)

    page.get_by_test_id("filter-status-saved").check()
    expect(page.get_by_test_id("job-row")).to_have_count(0)
    page.get_by_test_id("filter-status-saved").uncheck()
    expect(page.get_by_test_id("job-row").first).to_be_visible()

    select_tab(page, TRADING_LABEL)
    page.get_by_test_id("filter-status-saved").check()
    expect(page.get_by_test_id("job-row")).to_have_count(1)
    expect(page.get_by_test_id("job-title")).to_have_text(TRADING_TOP_TITLE)

    page.reload()
    expect(tab(page, TRADING_LABEL)).to_have_attribute("aria-selected", "true")
    expect(page.get_by_test_id("filter-status-saved")).to_be_checked()
    expect(page.get_by_test_id("job-row")).to_have_count(1)
    expect(page.get_by_test_id("job-title")).to_have_text(TRADING_TOP_TITLE)
    expect(page.get_by_test_id("job-verdict")).to_have_text("Strong Target")

    page.get_by_test_id("filter-status-saved").uncheck()
    expect(page.get_by_test_id("job-row")).to_have_count(len(trading_titles))
    assert job_titles(page) == trading_titles

    assert_ranking_requests(mock_world, {TRADING_LABEL: "kernel bypass", CRYPTO_LABEL: "Solana validator"})


def assert_ranking_requests(world: MockWorld, distinctive_phrase_by_label: dict[str, str]) -> None:
    ranking_calls = world.calls_of("ranking")
    assert ranking_calls
    assert {c.authorization for c in ranking_calls} == {f"Bearer {API_KEY}"}
    assert INTERN_TITLE not in {c.job_title for c in ranking_calls}
    for label, phrase in distinctive_phrase_by_label.items():
        sent = [c for c in ranking_calls if c.resume_label == label]
        assert sent, f"no ranking requests for {label}"
        assert all(phrase in c.resume_text for c in sent)
        others = [p for other, p in distinctive_phrase_by_label.items() if other != label]
        assert not any(p in c.resume_text for c in sent for p in others)


def wait_for_sync(base_url: str) -> dict:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        run = httpx.get(f"{base_url}/api/sync/latest", timeout=5).json()
        if run and run["status"] != "running":
            return run
        time.sleep(0.3)
    raise TimeoutError("sync did not finish")


def test_sync_surfaces_ai_discovered_role(api_app_url: str, mock_world: MockWorld) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    resume = api.post(
        "/api/resumes",
        files={"file": ("api.txt", b"Rust and Solana validator engineer", "text/plain")},
        data={"label": "API Resume"},
    )
    resume.raise_for_status()
    resume_id = resume.json()["id"]

    api.post("/api/sync", json={"scrape": True, "discover": True, "rank": True}).raise_for_status()
    run = wait_for_sync(api_app_url)
    assert run["status"] == "succeeded", run
    assert run["stats"].get("discovered_jobs") == 1

    jobs = api.get(f"/api/resumes/{resume_id}/jobs").json()["items"]
    discovered = [j for j in jobs if j["source"] == "ai_discovery"]
    assert [j["title"] for j in discovered] == [DISCOVERED_TITLE]
    assert discovered[0]["canonical_url"].startswith(mock_world.url)
    assert discovered[0]["ranking"] is not None
    assert {c.authorization for c in mock_world.calls_of("discovery")} == {f"Bearer {API_KEY}"}


def test_import_resumes_from_url_creates_one_tab_per_pdf(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    page.goto(api_app_url)
    page.get_by_test_id("upload-resume-btn").click()
    page.get_by_test_id("resume-source-url").click()
    page.get_by_test_id("resume-url-input").fill(f"{mock_world.url}/cv/")
    page.get_by_test_id("resume-label-input").fill("Web")
    page.get_by_test_id("resume-upload-submit").click()

    expect(tab(page, "Web · systems")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "Web · quant")).to_be_visible()

    page.get_by_role("button", name="Edit resume").click()
    expect(page.get_by_test_id("resume-source-url")).to_have_text(f"{mock_world.url}/cv/systems.pdf")
    page.get_by_test_id("resume-refresh").click()
    expect(page.get_by_test_id("resume-refresh-result")).to_have_text("Already up to date.")


def test_interview_prep_pack_shows_every_section(page: Page, api_app_url: str, mock_world: MockWorld) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    system_settings = api.get("/api/admin/settings").json() | {"searxng_url": mock_world.url}
    api.put("/api/admin/settings", json=system_settings).raise_for_status()
    api.post(
        "/api/resumes",
        files={"file": ("prep.txt", b"C++ kernel bypass engineer", "text/plain")},
        data={"label": "Prep Resume"},
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"

    page.goto(api_app_url)
    page.get_by_test_id("job-row").filter(has_text="Senior C++ Low-Latency Trading Engineer").click()
    page.get_by_test_id("prep-start").click()

    expect(page.get_by_test_id("prep-concepts")).to_contain_text(PREP_CONCEPT, timeout=20_000)
    expect(page.get_by_test_id("prep-questions")).to_contain_text(PREP_QUESTION)
    expect(page.get_by_test_id("prep-questions").get_by_role("link", name="Onsite report")).to_have_attribute(
        "href", f"{mock_world.url}/reports/1"
    )
    expect(page.get_by_test_id("prep-leetcode")).to_contain_text("LRU Cache")
    expect(page.get_by_test_id("prep-leetcode")).to_contain_text("Two Sum")
    expect(page.get_by_test_id("prep-focus")).to_contain_text(PREP_FOCUS_ACTION)
    expect(page.get_by_test_id("prep-note")).to_have_count(0)

    with page.expect_download() as download_info:
        page.get_by_test_id("prep-download").click()
    pdf = Path(download_info.value.path()).read_bytes()
    assert pdf[:4] == b"%PDF"
    assert len(PdfReader(io.BytesIO(pdf)).get_fields() or {}) >= 4


def test_find_hiring_manager_lists_contacts_and_drafts_a_message(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    system_settings = api.get("/api/admin/settings").json() | {"searxng_url": mock_world.url}
    api.put("/api/admin/settings", json=system_settings).raise_for_status()
    api.post(
        "/api/resumes",
        files={"file": ("contacts.txt", b"C++ kernel bypass engineer", "text/plain")},
        data={"label": "Contacts Resume"},
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"

    page.goto(api_app_url)
    page.get_by_test_id("job-row").filter(has_text="Senior C++ Low-Latency Trading Engineer").click()
    page.get_by_test_id("contacts-start").click()

    contact = page.get_by_test_id("contact")
    expect(contact).to_contain_text(CONTACT_NAME, timeout=20_000)
    expect(contact).to_contain_text(CONTACT_TITLE)
    expect(contact.get_by_role("link", name="Source")).to_have_attribute("href", f"{mock_world.url}/team")
    expect(page.get_by_test_id("contacts-email-pattern")).to_contain_text("guess")

    with page.expect_response(lambda r: r.url.endswith("/contacts/message")):
        contact.get_by_role("button", name="Draft message").click()
    expect(contact.get_by_role("textbox", name=f"Message to {CONTACT_NAME}")).to_have_value(CONTACT_MESSAGE)
    assert len(mock_world.calls_of("contacts")) == 1
    assert len(mock_world.calls_of("contact_message")) == 1


def test_cover_letter_is_written_edited_downloaded_and_regenerated(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    resume = api.post(
        "/api/resumes",
        files={"file": ("letter.txt", b"C++ kernel bypass engineer", "text/plain")},
        data={"label": "Letter Resume"},
    )
    resume.raise_for_status()
    api.patch(
        f"/api/resumes/{resume.json()['id']}", json={"cover_letter_sample": "Hello there,\n\nCheers, Alex"}
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"
    calls_before = len(mock_world.calls_of("cover_letter"))

    page.goto(api_app_url)
    select_tab(page, "Letter Resume")
    page.get_by_test_id("job-row").filter(has_text="Senior C++ Low-Latency Trading Engineer").click()
    page.get_by_test_id("cover-letter-start").click()

    body = page.get_by_test_id("cover-letter-body")
    expect(body).to_have_value(COVER_LETTER_TEXT, timeout=20_000)
    assert "Cheers, Alex" in json.dumps(mock_world.calls_of("cover_letter")[calls_before].payload)

    body.fill("My edited letter.")
    page.get_by_test_id("cover-letter-save").click()
    expect(page.get_by_test_id("cover-letter-save")).to_be_disabled()
    page.reload()
    page.get_by_test_id("job-row").filter(has_text="Senior C++ Low-Latency Trading Engineer").click()
    expect(page.get_by_test_id("cover-letter-body")).to_have_value("My edited letter.")

    docx_href = page.get_by_test_id("cover-letter-docx").get_attribute("href")
    download = httpx.get(f"{api_app_url}{docx_href}")
    assert download.status_code == 200 and download.content[:2] == b"PK"

    page.get_by_test_id("cover-letter-notes").fill("shorter, lead with the gateway")
    page.get_by_test_id("cover-letter-regenerate").click()
    page.get_by_test_id("cover-letter-confirm-yes").click()
    expect(page.get_by_test_id("cover-letter-body")).to_have_value(COVER_LETTER_TEXT, timeout=20_000)
    regenerated = mock_world.calls_of("cover_letter")[-1].payload
    assert "Revise this draft: shorter, lead with the gateway" in json.dumps(regenerated)
    assert "My edited letter." in json.dumps(regenerated)


def test_apply_kit_drafts_answers_keeps_edits_and_marks_applied(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    resume = api.post(
        "/api/resumes",
        files={"file": ("kit.txt", b"Alex Trader alex@kit.example C++ kernel bypass engineer", "text/plain")},
        data={"label": "Kit Resume"},
    )
    resume.raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"

    page.goto(api_app_url)
    select_tab(page, "Kit Resume")
    page.get_by_test_id("open-provider-settings").click()
    page.get_by_test_id("profile-first-name").fill("Alex")
    page.get_by_test_id("profile-last-name").fill("Trader")
    page.get_by_test_id("profile-email").fill("alex@kit.example")
    page.get_by_test_id("profile-eeo-gender").fill("Male")
    page.get_by_test_id("profile-save").click()
    expect(page.get_by_test_id("profile-saved")).to_be_visible()
    page.get_by_test_id("provider-modal-close").click()

    job_row = page.get_by_test_id("job-row").filter(has_text=TRADING_TOP_TITLE)
    job_row.click()
    page.get_by_test_id("apply-kit-start").click()
    expect(page.get_by_test_id("apply-kit-answer-first_name")).to_have_value("Alex", timeout=20_000)
    expect(page.get_by_test_id("apply-kit-answer-email")).to_have_value("alex@kit.example")
    expect(page.get_by_test_id("apply-kit-answer-demographic_7001")).to_have_value("8001")
    essay = page.get_by_test_id("apply-kit-answer-question_5001")
    expect(essay).to_have_value(APPLY_KIT_ESSAY)
    expect(page.get_by_test_id("apply-kit-low-question_5002")).to_contain_text("Check this one")
    expect(page.get_by_test_id("apply-kit-needs-you-question_5003")).to_contain_text(
        "Read and tick this yourself"
    )

    kit_prompt = json.dumps(mock_world.calls_of("apply_kit")[-1].payload)
    assert "alex@kit.example" not in kit_prompt and "Male" not in kit_prompt
    assert "arbitration" not in kit_prompt and "question_5003" not in kit_prompt

    essay.fill("My edited answer.")
    page.get_by_test_id("apply-kit-save").click()
    expect(page.get_by_test_id("apply-kit-save")).to_be_disabled()
    page.reload()
    job_row.click()
    expect(page.get_by_test_id("apply-kit-answer-question_5001")).to_have_value("My edited answer.")

    page.get_by_test_id("apply-kit-mark-applied").click()
    expect(page.get_by_test_id("apply-kit-mark-applied")).to_be_disabled()
    resume_id = resume.json()["id"]
    jobs = httpx.get(f"{api_app_url}/api/resumes/{resume_id}/jobs", timeout=10).json()["items"]
    target = next(j for j in jobs if j["title"] == TRADING_TOP_TITLE)
    assert target["status"] == "applied"


def test_ashby_kit_reads_job_questions_and_leaves_acknowledgements_to_the_user(
    api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    resume = api.post(
        "/api/resumes",
        files={"file": ("ashby.txt", b"Rust Solana validator engineer", "text/plain")},
        data={"label": "Ashby Kit"},
    )
    resume.raise_for_status()
    resume_id = resume.json()["id"]
    api.put(
        "/api/applicant-profile",
        json={
            "first_name": "Sam",
            "last_name": "Chain",
            "email": "sam@chain.example",
            "eeo_veteran_status": "Decline to self-identify",
        },
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"
    jobs = api.get(f"/api/resumes/{resume_id}/jobs").json()["items"]
    job_id = next(j["id"] for j in jobs if j["title"] == CRYPTO_TOP_TITLE)

    api.post(f"/api/resumes/{resume_id}/jobs/{job_id}/apply-kit", json={}).raise_for_status()
    deadline = time.monotonic() + 30
    while (kit := api.get(f"/api/resumes/{resume_id}/jobs/{job_id}/apply-kit").json())["status"] == "pending":
        assert time.monotonic() < deadline, "apply kit stayed pending"
        time.sleep(0.3)

    assert kit["status"] == "ready", kit
    assert kit["ats"] == "ashby" and kit["apply_url"].endswith("/application")
    assert {q["key"] for q in kit["questions"]} == {
        "_systemfield_name",
        "_systemfield_email",
        "_systemfield_resume",
        "ashby-why",
        "ashby-ack",
        "ashby-vet",
    }
    answers = kit["answers"]
    assert answers["_systemfield_name"]["value"] == "Sam Chain"
    assert answers["ashby-vet"]["value"] == "v3"
    assert answers["ashby-ack"]["needs_you"] is True and answers["ashby-ack"]["value"] == []
    kit_prompt = json.dumps(mock_world.calls_of("apply_kit")[-1].payload)
    assert "ashby-why" in kit_prompt
    assert "arbitration" not in kit_prompt and "sam@chain.example" not in kit_prompt


def test_app_is_installable_and_offers_notifications(page: Page, api_app_url: str) -> None:
    page.goto(api_app_url)
    manifest_link = page.locator('link[rel="manifest"]')
    assert manifest_link.get_attribute("crossorigin") == "use-credentials"
    manifest = httpx.get(f"{api_app_url}{manifest_link.get_attribute('href')}")
    assert manifest.status_code == 200
    assert manifest.json()["name"] == "RoleRadar"

    worker_script = page.evaluate("navigator.serviceWorker.ready.then((r) => r.active.scriptURL)")
    assert worker_script == f"{api_app_url}/sw.js"
    assert httpx.get(f"{api_app_url}/sw.js").headers["cache-control"] == "no-cache"

    page.get_by_test_id("open-provider-settings").click()
    expect(page.get_by_test_id("notification-settings")).to_be_visible()
    expect(page.get_by_test_id("notification-status")).to_be_visible()


def test_ranking_never_searches_and_a_second_sync_skips_discovery(
    api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "venice",
            "name": "E2E Venice",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
            "web_search": True,
        },
    ).raise_for_status()
    api.post(
        "/api/resumes",
        files={"file": ("api.txt", b"Rust and Solana validator engineer", "text/plain")},
        data={"label": "API Resume"},
    ).raise_for_status()
    mock_world.llm_calls.clear()

    def sync() -> dict:
        api.post("/api/sync", json={"scrape": True, "discover": True, "rank": True}).raise_for_status()
        run = wait_for_sync(api_app_url)
        assert run["status"] == "succeeded", run
        return run

    def search_flags(kind: str) -> set[str]:
        return {c.payload["venice_parameters"]["enable_web_search"] for c in mock_world.calls_of(kind)}

    first = sync()
    assert search_flags("ranking") == {"off"}
    assert search_flags("discovery") == {"on"}
    assert re.fullmatch(r"\S+ AI usage: \d+ calls \(\d+ with web search\), .*", first["log"][-1]), first[
        "log"
    ]
    assert first["stats"]["ai_usage"]["web_search_calls"] == len(mock_world.calls_of("discovery"))

    discovery_calls = len(mock_world.calls_of("discovery"))
    second = sync()
    assert len(mock_world.calls_of("discovery")) == discovery_calls
    assert any("AI discovery skipped (last ran" in line for line in second["log"]), second["log"]


def test_feedback_becomes_a_learned_note_that_reaches_the_next_ranking(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    api.post(
        "/api/resumes",
        files={"file": ("taste.txt", b"Alex Trader C++ kernel bypass engineer", "text/plain")},
        data={"label": "Taste Resume"},
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    assert wait_for_sync(api_app_url)["status"] == "succeeded"

    page.goto(api_app_url)
    select_tab(page, "Taste Resume")
    job_row = page.get_by_test_id("job-row").filter(has_text=TRADING_TOP_TITLE)
    job_row.click()
    page.get_by_test_id("job-feedback-down").click()
    page.get_by_test_id("job-feedback-note").fill("Too much customer-facing sales work")
    page.get_by_test_id("job-feedback-save").click()
    expect(page.get_by_test_id("job-feedback-down")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("job-feedback-save")).to_be_disabled()
    close_drawer(page)
    expect(job_row.get_by_test_id("job-feedback-marker")).to_be_visible()

    page.get_by_role("button", name="Edit resume").click()
    expect(page.get_by_test_id("edit-feedback-count")).to_contain_text("1 new rating")
    page.get_by_test_id("edit-preferences-refresh").click()
    expect(page.get_by_test_id("edit-learned-preferences")).to_have_value(PREFERENCES_NOTE)
    expect(page.get_by_test_id("edit-feedback-count")).to_contain_text("0 new ratings")
    assert "Too much customer-facing sales work" in json.dumps(mock_world.calls_of("preferences")[-1].payload)
    page.get_by_role("button", name="Save", exact=True).click()

    ranking_calls_before = len(mock_world.calls_of("ranking"))
    job_row.click()
    page.get_by_test_id("job-rescore-btn").click()
    deadline = time.monotonic() + 20
    while len(mock_world.calls_of("ranking")) == ranking_calls_before and time.monotonic() < deadline:
        time.sleep(0.2)
    rescored = mock_world.calls_of("ranking")[ranking_calls_before:]
    assert len(rescored) == 1
    assert PREFERENCES_NOTE in json.dumps(rescored[0].payload)


def test_review_model_corrects_top_matches_and_the_drawer_says_so(
    page: Page, api_app_url: str, mock_world: MockWorld
) -> None:
    rank_model, review_model = f"{MODEL}-fast", f"{MODEL}-review"
    api = httpx.Client(base_url=api_app_url, timeout=10)
    api.post(
        "/api/providers",
        json={
            "type": "local",
            "name": "E2E Mock",
            "base_url": f"{mock_world.url}/v1",
            "model": MODEL,
            "rank_model": rank_model,
            "review_model": review_model,
            "api_key": API_KEY,
        },
    ).raise_for_status()
    api.post(
        "/api/resumes",
        files={"file": ("rev.md", TRADING_RESUME.encode(), "text/markdown")},
        data={"label": "Review Resume"},
    ).raise_for_status()
    api.post("/api/sync", json={"scrape": True, "discover": False, "rank": True}).raise_for_status()
    run = wait_for_sync(api_app_url)
    assert run["status"] == "succeeded", run

    mine = [c for c in mock_world.llm_calls if c.resume_label == "Review Resume"]
    first_pass = [c for c in mine if c.kind == "ranking"]
    reviews = [c for c in mine if c.kind == "review"]
    assert reviews, run["log"]
    assert {c.payload["model"] for c in first_pass} == {rank_model}
    assert {c.payload["model"] for c in reviews} == {review_model}

    page.goto(api_app_url)
    select_tab(page, "Review Resume")
    page.get_by_test_id("job-row").filter(has_text=TRADING_TOP_TITLE).click()
    expect(page.get_by_test_id("job-review-note")).to_contain_text(f"Reviewed by {review_model}")

    page.get_by_test_id("job-feedback-learned-link").click()
    expect(page.get_by_test_id("edit-learned-preferences")).to_be_visible()
    page.keyboard.press("Escape")

    page.get_by_test_id("open-provider-settings").click()
    expect(page.get_by_test_id("provider-rank-model")).to_have_value(rank_model)
    expect(page.get_by_test_id("provider-review-model")).to_have_value(review_model)
    page.get_by_test_id("provider-review-model").fill("")
    with page.expect_response(lambda r: "/api/providers/" in r.url and r.request.method == "PATCH"):
        page.get_by_test_id("provider-save-btn").click()
    saved = api.get("/api/providers").json()[0]
    assert (saved["rank_model"], saved["review_model"], saved["writing_model"]) == (rank_model, None, None)
