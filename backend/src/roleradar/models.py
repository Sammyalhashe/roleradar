from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

OWNER_ID = 1
AGGREGATOR_ATS_TYPES = {"hn", "builtin"}


def utcnow() -> datetime:
    return datetime.now(UTC)


def _owner_fk(default: int | None = OWNER_ID):
    # Nullable so db.py can add it to old tables; unset rows belong to the owner, as the migration decides.
    return mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=True, default=default
    )


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[str]: JSON, list[dict[str, Any]]: JSON}


class AtsType(StrEnum):
    greenhouse = "greenhouse"
    ashby = "ashby"
    lever = "lever"
    custom = "custom"
    hn = "hn"
    builtin = "builtin"


class VerifyStatus(StrEnum):
    unverified = "unverified"
    ok = "ok"
    needs_discovery = "needs_discovery"
    failed = "failed"


class JobStatusValue(StrEnum):
    unreviewed = "unreviewed"
    saved = "saved"
    applied = "applied"
    dismissed = "dismissed"


class Verdict(StrEnum):
    strong_target = "Strong Target"
    worth_applying = "Worth Applying"
    stretch = "Stretch / Pivot"
    skip = "Skip"


class ProviderType(StrEnum):
    local = "local"
    openrouter = "openrouter"
    anthropic = "anthropic"
    openai = "openai"
    venice = "venice"
    claude_cli = "claude_cli"
    codex_cli = "codex_cli"


class WorkMode(StrEnum):
    onsite = "onsite"
    hybrid = "hybrid"
    remote = "remote"
    unknown = "unknown"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    applicant_profile: Mapped[dict[str, Any]] = mapped_column(default=dict)
    last_discovery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Resume(Base):
    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = _owner_fk()
    label: Mapped[str] = mapped_column(String(120))
    filename: Mapped[str] = mapped_column(String(255))
    file_type: Mapped[str] = mapped_column(String(8))
    file_path: Mapped[str] = mapped_column(String(512))
    extracted_text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True, default=None)
    track_tags: Mapped[list[str]] = mapped_column(default=list)
    standing_context: Mapped[str] = mapped_column(Text, default="")
    cover_letter_sample: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    cover_letter_sample_filename: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    # Nullable so db.py can add the column to existing databases; None reads as "".
    learned_preferences: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    preferences_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    tab_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (UniqueConstraint("ats_type", "slug", name="uq_company_board"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # category, enabled and priority are per user now (UserCompany); kept for the NOT NULL legacy column.
    category: Mapped[str] = mapped_column(String(100), index=True, default="")
    ats_type: Mapped[str] = mapped_column(String(20))
    slug: Mapped[str | None] = mapped_column(String(200))
    careers_url: Mapped[str | None] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[str | None] = mapped_column(String(10))
    verify_status: Mapped[str] = mapped_column(String(20), default=VerifyStatus.unverified)
    verify_note: Mapped[str | None] = mapped_column(Text)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_scraped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserCompany(Base):
    __tablename__ = "user_companies"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    category: Mapped[str] = mapped_column(String(100))
    priority: Mapped[str | None] = mapped_column(String(10))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("company_id", "normalized_title", "location", name="uq_job_identity"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), index=True
    )
    company_name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(40))
    external_id: Mapped[str | None] = mapped_column(String(200))
    canonical_url: Mapped[str] = mapped_column(String(1024), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    normalized_title: Mapped[str] = mapped_column(String(300))
    location: Mapped[str] = mapped_column(String(300), default="")
    work_mode: Mapped[str] = mapped_column(String(10), default=WorkMode.unknown)
    salary_text: Mapped[str | None] = mapped_column(Text)
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_max: Mapped[int | None] = mapped_column(Integer)
    tech_keywords: Mapped[list[str]] = mapped_column(default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    # Legacy: prefilter_* moved to JobFilter and notified_at to JobStatus; no longer read.
    prefilter_passed: Mapped[bool] = mapped_column(Boolean, default=True)
    prefilter_reason: Mapped[str | None] = mapped_column(String(200))
    prefilter_override: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discovered_for_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True, default=None
    )


class JobFilter(Base):
    __tablename__ = "job_filters"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    passed: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str | None] = mapped_column(String(200))
    override: Mapped[bool] = mapped_column(Boolean, default=False)


class JobStatus(Base):
    __tablename__ = "job_status"

    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default=JobStatusValue.unreviewed)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    feedback: Mapped[str | None] = mapped_column(String(4), nullable=True, default=None)
    feedback_note: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)


class Ranking(Base):
    __tablename__ = "rankings"
    __table_args__ = (
        UniqueConstraint(
            "resume_id", "job_id", "resume_hash", "job_hash", "provider", "model", name="uq_ranking_cache"
        ),
        Index("ix_ranking_resume_job", "resume_id", "job_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"))
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    resume_hash: Mapped[str] = mapped_column(String(64))
    job_hash: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(200))
    fit_score: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(20))
    comp_reality_check: Mapped[str] = mapped_column(Text, default="")
    comp_viability: Mapped[float | None] = mapped_column(Float)
    why_it_fits_this_resume: Mapped[str] = mapped_column(Text, default="")
    buzzword_decode: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    missing_or_watchouts: Mapped[list[str]] = mapped_column(default=list)
    raw: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_model: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    first_pass: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, default=None)


class InterviewPrep(Base):
    __tablename__ = "interview_preps"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)
    job_hash: Mapped[str] = mapped_column(String(64), default="")
    provider: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    leetcode: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    concepts: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    notes: Mapped[list[str]] = mapped_column(default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class JobContacts(Base):
    __tablename__ = "job_contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)
    provider: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    contacts: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    email_pattern: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[list[str]] = mapped_column(default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class InterviewPrepFocus(Base):
    __tablename__ = "interview_prep_focus"
    __table_args__ = (UniqueConstraint("prep_id", "resume_id", name="uq_prep_focus"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    prep_id: Mapped[int] = mapped_column(ForeignKey("interview_preps.id", ondelete="CASCADE"))
    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"))
    resume_hash: Mapped[str] = mapped_column(String(64))
    items: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CoverLetter(Base):
    __tablename__ = "cover_letters"
    __table_args__ = (UniqueConstraint("job_id", "resume_id", name="uq_cover_letter"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    instructions: Mapped[str | None] = mapped_column(Text)
    job_hash: Mapped[str] = mapped_column(String(64), default="")
    resume_hash: Mapped[str] = mapped_column(String(64), default="")
    provider: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ApplyKit(Base):
    __tablename__ = "apply_kits"
    __table_args__ = (UniqueConstraint("job_id", "resume_id", name="uq_apply_kit"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    ats: Mapped[str | None] = mapped_column(String(20))
    apply_url: Mapped[str | None] = mapped_column(String(1024))
    coverage_note: Mapped[str | None] = mapped_column(Text)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    answers: Mapped[dict[str, Any]] = mapped_column(default=dict)
    job_hash: Mapped[str] = mapped_column(String(64), default="")
    profile_hash: Mapped[str] = mapped_column(String(64), default="")
    provider: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = _owner_fk()
    type: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120))
    base_url: Mapped[str | None] = mapped_column(String(512))
    api_key_enc: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(200))
    rank_model: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    review_model: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    writing_model: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    web_search: Mapped[bool] = mapped_column(Boolean, default=False)
    timeout_s: Mapped[int] = mapped_column(Integer, default=120)
    concurrency: Mapped[int] = mapped_column(Integer, default=4)
    extra: Mapped[dict[str, Any]] = mapped_column(default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_message: Mapped[str | None] = mapped_column(Text)
    owner: Mapped[User | None] = relationship(lazy="joined", viewonly=True)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = _owner_fk()
    endpoint: Mapped[str] = mapped_column(String(2048), unique=True)
    p256dh: Mapped[str] = mapped_column(String(256))
    auth: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NativePushToken(Base):
    __tablename__ = "native_push_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = _owner_fk()
    token: Mapped[str] = mapped_column(String(512), unique=True)
    platform: Mapped[str] = mapped_column(String(16), default="android")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncRun(Base):
    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Who started it; None is the scheduler.
    user_id: Mapped[int | None] = _owner_fk(None)
    status: Mapped[str] = mapped_column(String(12), default="running")
    phase: Mapped[str] = mapped_column(String(20), default="queued")
    options: Mapped[dict[str, Any]] = mapped_column(default=dict)
    progress_done: Mapped[int] = mapped_column(Integer, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, default=0)
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict)
    log: Mapped[list[str]] = mapped_column(default=list)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
