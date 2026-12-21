from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, HttpUrl, field_validator

from roleradar.config import get_settings
from roleradar.models import JobStatusValue, ProviderType, Verdict, WorkMode


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str


class AppStatus(BaseModel):
    ai_configured: bool
    active_provider: "ProviderOut | None"
    resume_count: int
    job_count: int
    company_count: int
    current_sync: "SyncRunOut | None"


JobFeedback = Literal["up", "down"]


class ResumeOut(ORM):
    id: int
    label: str
    filename: str
    file_type: str
    content_hash: str
    source_url: str | None = None
    track_tags: list[str]
    standing_context: str
    learned_preferences: Annotated[str, BeforeValidator(lambda value: value or "")] = ""
    preferences_updated_at: datetime | None = None
    feedback_count: int = 0
    tab_order: int
    active: bool
    text_preview: str = ""
    stale_ranking_count: int = 0
    has_cover_letter_sample: bool = False
    cover_letter_sample_filename: str | None = None
    cover_letter_sample_preview: str = ""
    created_at: datetime
    updated_at: datetime


class ResumeFromUrl(BaseModel):
    url: HttpUrl
    label: str = Field(min_length=1, max_length=120)
    track_tags: list[str] = Field(default_factory=list)
    standing_context: str | None = None


class ResumeUpdate(BaseModel):
    label: str | None = None
    track_tags: list[str] | None = None
    standing_context: str | None = None
    learned_preferences: str | None = None
    active: bool | None = None
    cover_letter_sample: str | None = None


class ResumeReorder(BaseModel):
    resume_ids: list[int]


class ResumeDefaults(BaseModel):
    standing_context: str = Field(default_factory=lambda: get_settings().default_standing_context)
    suggested_labels: list[str] = ["Trading & Low-Latency", "AI & Data Infra", "Crypto Infra"]


class BuzzwordDecode(BaseModel):
    phrase: str
    meaning: str


class RankingResult(BaseModel):
    """Strict structured output the LLM must return."""

    fit_score: int = Field(ge=0, le=100)
    verdict: Verdict
    comp_reality_check: str
    comp_viability: float | None = Field(default=None, ge=0, le=1)
    why_it_fits_this_resume: str
    buzzword_decode: list[BuzzwordDecode] = []
    missing_or_watchouts: list[str] = []


class FirstPass(BaseModel):
    fit_score: int
    verdict: Verdict


class RankingOut(ORM):
    id: int
    resume_id: int
    job_id: int
    provider: str
    model: str
    fit_score: int
    verdict: Verdict
    comp_reality_check: str
    comp_viability: float | None
    why_it_fits_this_resume: str
    buzzword_decode: list[BuzzwordDecode]
    missing_or_watchouts: list[str]
    created_at: datetime
    reviewed_model: str | None = None
    first_pass: FirstPass | None = None


class JobBase(ORM):
    id: int
    company_id: int | None
    company_name: str
    company_category: str | None = None
    source: str
    canonical_url: str
    title: str
    location: str
    work_mode: WorkMode
    salary_text: str | None
    salary_min: int | None
    salary_max: int | None
    tech_keywords: list[str]
    posted_at: datetime | None
    prefilter_passed: bool
    prefilter_reason: str | None
    prefilter_override: bool
    first_seen_at: datetime


class JobRow(JobBase):
    """A job as seen from one resume tab."""

    status: JobStatusValue = JobStatusValue.unreviewed
    ranking: RankingOut | None = None
    ranking_stale: bool = False
    feedback: JobFeedback | None = None
    feedback_note: str | None = None


class JobDetail(JobRow):
    description: str


class LeetCodeProblem(BaseModel):
    title: str
    url: str
    difficulty: str
    frequency: float
    topics: list[str]
    sources: list[str]


class PrepConcept(BaseModel):
    concept: str
    why: str
    priority: Literal["core", "useful"]


class PrepQuestion(BaseModel):
    question: str
    kind: str
    source_url: str
    source_title: str
    unverified: bool = False


class PrepFocusItem(BaseModel):
    concept: str
    why: str
    action: str


class CoverLetterRequest(BaseModel):
    instructions: str | None = None
    force: bool = False


class CoverLetterEdit(BaseModel):
    body: str


class CoverLetterOut(BaseModel):
    id: int
    job_id: int
    resume_id: int
    status: Literal["pending", "ready", "failed"]
    error: str | None
    body: str
    edited: bool
    instructions: str | None
    provider: str | None
    model: str | None
    stale: bool
    updated_at: datetime


class StandardAnswer(BaseModel):
    question: str = ""
    answer: str = ""


class ApplicantProfile(BaseModel):
    first_name: str = ""
    last_name: str = ""
    preferred_name: str = ""
    pronouns: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin: str = ""
    github: str = ""
    website: str = ""
    current_company: str = ""
    current_title: str = ""
    work_authorization_us: str = ""
    work_authorization_canada: str = ""
    requires_sponsorship_us: bool | None = None
    requires_sponsorship_canada: bool | None = None
    willing_to_relocate: bool | None = None
    notice_period: str = ""
    salary_expectation: str = ""
    how_did_you_hear: str = ""
    eeo_gender: str = ""
    eeo_race_ethnicity: str = ""
    eeo_hispanic_latino: str = ""
    eeo_veteran_status: str = ""
    eeo_disability_status: str = ""
    standard_answers: list[StandardAnswer] = []


class ApplyOption(BaseModel):
    value: str
    label: str


class ApplyQuestion(BaseModel):
    key: str
    label: str
    required: bool = False
    kind: Literal["text", "textarea", "select", "multiselect", "file"] = "text"
    options: list[ApplyOption] = []
    group: Literal["standard", "custom", "location", "demographic", "compliance"] = "custom"


class ApplyAnswer(BaseModel):
    value: str | list[str] = ""
    confidence: Literal["high", "low"] = "high"
    note: str = ""
    edited: bool = False
    needs_you: bool = False


class ApplyKitRequest(BaseModel):
    force: bool = False


class ApplyKitEdit(BaseModel):
    answers: dict[str, str | list[str]]


class ApplyKitOut(BaseModel):
    id: int
    job_id: int
    resume_id: int
    status: Literal["pending", "ready", "failed"]
    error: str | None
    ats: str | None
    apply_url: str | None
    coverage_note: str | None
    questions: list[ApplyQuestion]
    answers: dict[str, ApplyAnswer]
    files: dict[str, str | None]
    provider: str | None
    model: str | None
    stale: bool
    updated_at: datetime


class PrepOut(BaseModel):
    id: int
    job_id: int
    status: Literal["pending", "ready", "failed"]
    error: str | None
    provider: str | None
    model: str | None
    leetcode: list[LeetCodeProblem]
    concepts: list[PrepConcept]
    questions: list[PrepQuestion]
    notes: list[str]
    stale: bool
    focus: list[PrepFocusItem] | None
    focus_stale: bool
    leetcode_credits: dict[str, str]
    updated_at: datetime


class ContactOut(BaseModel):
    name: str
    title: str
    role: Literal["hiring_manager", "recruiter", "team_member"]
    email: str | None
    profile_url: str | None
    source_url: str
    confidence: Literal["high", "medium", "low"]
    why: str
    unverified: bool
    source: Literal["posting", "ai"]


class JobContactsOut(ORM):
    id: int
    job_id: int
    status: Literal["pending", "ready", "failed"]
    error: str | None
    provider: str | None
    model: str | None
    contacts: list[ContactOut]
    email_pattern: str | None
    notes: list[str]
    updated_at: datetime


class ContactMessageIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=200)


class ContactMessageOut(BaseModel):
    subject: str
    body: str


class JobList(BaseModel):
    resume_id: int
    total: int
    ranked: int
    pool: int
    items: list[JobRow]


JobSort = Literal["fit", "comp", "posted", "company"]


class JobStatusUpdate(BaseModel):
    status: JobStatusValue


class JobFeedbackUpdate(BaseModel):
    rating: JobFeedback | None
    comment: str | None = Field(default=None, max_length=500)


class PrefilterOverride(BaseModel):
    override: bool


class JobCompare(BaseModel):
    job: JobDetail
    a: "ResumeRanking"
    b: "ResumeRanking"


class ResumeRanking(BaseModel):
    resume_id: int
    label: str
    ranking: RankingOut | None


CompanyPriority = Literal["high", "normal", "low"]


class CompanyOut(ORM):
    id: int
    name: str
    category: str
    ats_type: str
    slug: str | None
    careers_url: str | None
    enabled: bool
    priority: CompanyPriority = "normal"
    verify_status: str
    verify_note: str | None
    last_verified_at: datetime | None
    last_scraped_at: datetime | None
    job_count: int = 0

    @field_validator("priority", mode="before")
    @classmethod
    def _null_priority_is_normal(cls, value: str | None) -> str:
        return value or "normal"


class CompanyCreate(BaseModel):
    name: str
    category: str
    ats_type: Literal["greenhouse", "ashby", "lever", "custom", "hn", "builtin"]
    slug: str | None = None
    careers_url: str | None = None
    enabled: bool = True
    priority: CompanyPriority = "normal"


class CompanyUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    ats_type: Literal["greenhouse", "ashby", "lever", "custom", "hn", "builtin"] | None = None
    slug: str | None = None
    careers_url: str | None = None
    enabled: bool | None = None
    priority: CompanyPriority | None = None


class ProviderTypeInfo(BaseModel):
    type: ProviderType
    display_name: str
    default_base_url: str | None
    default_model: str | None = None
    requires_api_key: bool
    supports_web_search: bool
    available: bool
    unavailable_reason: str | None = None
    admin_only: bool = False


class ProviderLoginOut(BaseModel):
    status: Literal["idle", "pending", "done", "failed"]
    signed_in: bool = False
    url: str | None = None
    user_code: str | None = None
    needs_code: bool = False
    error: str | None = None


class ProviderLoginCode(BaseModel):
    code: str = Field(min_length=1, max_length=2048)


class ProviderBase(BaseModel):
    type: ProviderType
    name: str
    base_url: str | None = None
    model: str
    rank_model: str | None = None
    review_model: str | None = None
    writing_model: str | None = None
    web_search: bool = False
    timeout_s: int = Field(default=120, ge=5, le=1800)
    concurrency: int = Field(default=4, ge=1, le=64)
    extra: dict = {}


class ProviderCreate(ProviderBase):
    api_key: str | None = None
    activate: bool = True


class ProviderUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    model: str | None = None
    rank_model: str | None = None
    review_model: str | None = None
    writing_model: str | None = None
    web_search: bool | None = None
    timeout_s: int | None = Field(default=None, ge=5, le=1800)
    concurrency: int | None = Field(default=None, ge=1, le=64)
    extra: dict | None = None
    api_key: str | None = Field(
        default=None, description="Omit to keep the stored key; empty string clears it"
    )


class ProviderOut(ProviderBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    api_key_masked: str | None
    is_active: bool
    last_test_ok: bool | None
    last_test_message: str | None


class ConnectionTestResult(BaseModel):
    ok: bool
    message: str
    latency_ms: int | None = None
    model_available: bool | None = None


class SystemSettings(BaseModel):
    """Server-wide settings, admin only."""

    searxng_url: str | None = None
    sync_interval_minutes: int = 0
    discovery_interval_hours: int = Field(default=24, ge=0)
    ashby_form_api: bool = True


class UserSettings(BaseModel):
    comp_baseline: int = Field(default_factory=lambda: get_settings().default_comp_baseline)
    prefilter_enabled: bool = True
    prefilter_exclude_title_patterns: list[str] = [
        r"\bintern(ship)?\b",
        r"\bjunior\b",
        r"\bnew grad\b",
        r"\bentry[- ]level\b",
        r"\bcampus\b",
        r"\bgraduate\b",
        r"\buniversity\b",
        r"\b(summer|fall|spring|winter) 20\d\d\b",
        r"\brecruit(er|ing)\b",
        r"\bsales\b",
        r"\baccount (executive|manager)\b",
        r"\bmarketing\b",
        r"\blegal\b",
        r"\bcounsel\b",
        r"\bpayroll\b",
        r"\bhr\b",
    ]
    prefilter_require_engineering: bool = True
    prefilter_target_locations: list[str] = []
    discovery_enabled: bool = True
    max_rank_per_sync: int = 200
    max_review_per_sync: int = Field(default=15, ge=0)
    notify_min_fit: int | None = Field(default=80, ge=0, le=100)
    min_credit_usd: float = Field(default=0.5, ge=0)


class AppSettingsOut(SystemSettings, UserSettings):
    """The settings one user's work runs with: the system's plus their own."""


class MeOut(BaseModel):
    email: str
    name: str
    is_admin: bool


class StarterWatchlistOut(BaseModel):
    subscribed: int


class PushKeyOut(BaseModel):
    public_key: str


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscriptionIn(BaseModel):
    endpoint: str
    keys: PushKeys


class PushUnsubscribe(BaseModel):
    endpoint: str


class NativePushTokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    platform: Literal["android"] = "android"


class NativePushTokenDelete(BaseModel):
    token: str


class PushTestOut(BaseModel):
    sent: int


class SyncRequest(BaseModel):
    scrape: bool = True
    discover: bool = True
    rank: bool = True
    resume_ids: list[int] | None = None
    company_ids: list[int] | None = None


SyncPhase = Literal["queued", "resumes", "scraping", "filtering", "discovering", "ranking", "done"]


class SyncRunOut(ORM):
    id: int
    status: Literal["running", "succeeded", "failed", "cancelled"]
    phase: SyncPhase
    progress_done: int
    progress_total: int
    stats: dict
    log: list[str]
    error: str | None
    started_at: datetime
    finished_at: datetime | None


AppStatus.model_rebuild()
JobCompare.model_rebuild()
