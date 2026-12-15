import io
from datetime import UTC, datetime

from pypdf import PdfReader

from roleradar.models import Job
from roleradar.prep.export import prep_to_pdf
from roleradar.prep.leetcode import DATASET_CREDITS
from roleradar.schemas import (
    LeetCodeProblem,
    PrepConcept,
    PrepFocusItem,
    PrepOut,
    PrepQuestion,
)

JOB_URL = "https://acme.example/jobs/1"
LRU_URL = "https://leetcode.com/problems/lru-cache"
TWO_SUM_URL = "https://leetcode.com/problems/two-sum"
REPORT_URL = "https://leetcode.com/discuss/interview-experience/1"
BLOG_URL = "https://blog.example/x?a=1&b=2"


def make_prep(**overrides) -> PrepOut:
    fields = dict(
        id=1,
        job_id=1,
        status="ready",
        error=None,
        provider="openai",
        model="gpt-x",
        leetcode=[
            LeetCodeProblem(
                title="LRU Cache",
                url=LRU_URL,
                difficulty="Medium",
                frequency=88.0,
                topics=["Design", "Hash Table"],
                sources=["liquidslr"],
            ),
            LeetCodeProblem(
                title="Two Sum <fast> & loose",
                url=TWO_SUM_URL,
                difficulty="Easy",
                frequency=70.0,
                topics=["Array"],
                sources=["liquidslr"],
            ),
        ],
        concepts=[
            PrepConcept(concept="Lock-free queues", why="Posting mentions low latency", priority="useful"),
            PrepConcept(concept="C++ memory model", why="Atomics in the posting", priority="core"),
        ],
        questions=[
            PrepQuestion(
                question="Design a low-latency order book",
                kind="system_design",
                source_url=REPORT_URL,
                source_title="Acme onsite",
            ),
            PrepQuestion(
                question="Explain memory_order_acquire 中",
                kind="coding",
                source_url=BLOG_URL,
                source_title="Blog",
                unverified=True,
            ),
            PrepQuestion(
                question="Sneaky",
                kind="coding",
                source_url="javascript:alert(1)",
                source_title="Evil",
            ),
        ],
        notes=["Web research was skipped.", "Bring <your> laptop & charger"],
        stale=False,
        focus=[PrepFocusItem(concept="Rust gap", why="No Rust", action="Skim the book")],
        focus_stale=False,
        leetcode_credits=DATASET_CREDITS,
        updated_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    return PrepOut(**{**fields, **overrides})


def make_job() -> Job:
    return Job(
        company_name="Acme & Sons",
        title="Low-latency C++ Engineer",
        canonical_url=JOB_URL,
    )


class PdfReaderView:
    def __init__(self, data: bytes):
        self.data = data
        self.reader = PdfReader(io.BytesIO(data))

    @property
    def text(self) -> str:
        return "\n".join(page.extract_text() for page in self.reader.pages)

    @property
    def fields(self) -> dict:
        return self.reader.get_fields() or {}

    @property
    def link_targets(self) -> list[str]:
        targets = []
        for page in self.reader.pages:
            for ref in page.get("/Annots", []) or []:
                annot = ref.get_object()
                if annot.get("/Subtype") == "/Link" and "/A" in annot:
                    targets.append(str(annot["/A"]["/URI"]))
        return targets


def render(prep: PrepOut) -> PdfReaderView:
    return PdfReaderView(prep_to_pdf(prep, make_job(), "Systems"))


def test_every_checkable_item_gets_a_unique_checkbox_field():
    pdf = render(make_prep())
    assert pdf.data[:4] == b"%PDF"
    fields = pdf.fields
    assert len(fields) == 1 + 2 + 2 + 3
    assert all(field.get("/FT") == "/Btn" for field in fields.values())


def test_checkbox_names_stay_unique_when_many_items_span_pages():
    questions = [
        PrepQuestion(
            question=f"Question {i} " + "word " * 40, kind="coding", source_url=BLOG_URL, source_title="B"
        )
        for i in range(60)
    ]
    pdf = render(make_prep(questions=questions))
    assert len(pdf.reader.pages) > 1
    assert len(pdf.fields) == 1 + 2 + 2 + 60


def test_links_cover_problems_sources_and_the_job_posting():
    targets = render(make_prep()).link_targets
    for url in (JOB_URL, LRU_URL, TWO_SUM_URL, REPORT_URL, BLOG_URL, *DATASET_CREDITS.values()):
        assert url in targets


def test_only_http_urls_become_links():
    targets = render(make_prep()).link_targets
    assert not any(target.startswith("javascript:") for target in targets)
    assert all(target.startswith(("http://", "https://")) for target in targets)


def test_text_has_sections_header_markup_safe_text_and_credits():
    text = " ".join(render(make_prep()).text.split())
    for expected in (
        "Interview prep",
        "Acme & Sons",
        "Low-latency C++ Engineer",
        "Resume: Systems",
        "Focus for this resume",
        "LeetCode",
        "Concepts",
        "Likely questions",
        "Notes",
        "Two Sum <fast> & loose",
        "(unverified)",
        "Bring <your> laptop & charger",
        "Page 1",
        *DATASET_CREDITS,
    ):
        assert expected in text


def test_non_latin1_characters_do_not_break_rendering():
    assert "Explain memory_order_acquire ?" in render(make_prep()).text


def test_empty_sections_are_left_out():
    pdf = render(make_prep(focus=None, leetcode=[], concepts=[], questions=[], notes=[]))
    assert pdf.fields == {}
    for heading in ("Focus for this resume", "LeetCode", "Concepts", "Likely questions", "Notes"):
        assert heading not in pdf.text
    assert "Interview prep" in pdf.text


def test_core_concepts_come_before_useful_ones():
    text = render(make_prep()).text
    assert text.index("C++ memory model") < text.index("Lock-free queues")
