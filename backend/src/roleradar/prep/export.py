import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from roleradar.coverletter.export import latin1_safe
from roleradar.models import Job
from roleradar.prep.leetcode import DATASET_CREDITS
from roleradar.schemas import PrepOut

CHECKBOX_SIZE = 11
CHECKBOX_GAP = 7
LINK_COLOR = "#0369a1"
MUTED = colors.HexColor("#52525b")
_STYLES = getSampleStyleSheet()
TITLE = ParagraphStyle("PrepTitle", parent=_STYLES["Title"], fontSize=18, leading=22, alignment=0)
HEADING = ParagraphStyle("PrepHeading", parent=_STYLES["Heading2"], spaceBefore=14, spaceAfter=6)
BODY = ParagraphStyle("PrepBody", parent=_STYLES["BodyText"], fontSize=10, leading=13)
DETAIL = ParagraphStyle("PrepDetail", parent=BODY, fontSize=8.5, leading=11, textColor=MUTED)
BULLET = ParagraphStyle("PrepBullet", parent=BODY, leftIndent=12, bulletIndent=2)


def _text(value: str) -> str:
    return escape(latin1_safe(value))


def _link(url: str, label: str) -> str:
    label = _text(label)
    if not url.lower().startswith(("http://", "https://")):
        return label
    return f'<a href="{escape(latin1_safe(url), {chr(34): "&quot;"})}" color="{LINK_COLOR}">{label}</a>'


class CheckItem(Flowable):
    """One fillable checkbox beside wrapped markup."""

    def __init__(self, field_name: str, markup: str, detail: str = ""):
        super().__init__()
        self.field_name = field_name
        self.paragraphs = [Paragraph(markup, BODY)] + ([Paragraph(detail, DETAIL)] if detail else [])
        self.indent = CHECKBOX_SIZE + CHECKBOX_GAP

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        self.width = avail_width
        self.height = sum(p.wrap(avail_width - self.indent, avail_height)[1] for p in self.paragraphs) + 4
        return self.width, self.height

    def draw(self) -> None:
        top = self.height - 2
        for paragraph in self.paragraphs:
            top -= paragraph.height
            paragraph.drawOn(self.canv, self.indent, top)
        first_line_height = BODY.leading
        self.canv.acroForm.checkbox(
            name=self.field_name,
            x=0,
            y=self.height - 2 - first_line_height + (first_line_height - CHECKBOX_SIZE) / 2,
            size=CHECKBOX_SIZE,
            borderColor=colors.black,
            fillColor=colors.white,
            textColor=colors.black,
            borderWidth=1,
            forceBorder=True,
            fieldFlags="",
            relative=True,
        )


def _section(title: str, items: list[Flowable]) -> list[Flowable]:
    if not items:
        return []
    return [KeepTogether([Paragraph(_text(title), HEADING), items[0]]), *items[1:]]


def _focus_items(prep: PrepOut) -> list[Flowable]:
    return [
        CheckItem(
            f"focus_{index}",
            f"<b>{_text(item.concept)}</b>: {_text(item.action)}",
            _text(item.why),
        )
        for index, item in enumerate(prep.focus or [])
    ]


def _leetcode_items(prep: PrepOut) -> list[Flowable]:
    return [
        CheckItem(
            f"lc_{index}",
            f"{_link(problem.url, problem.title)} &nbsp;<font size=8.5 color=\"#52525b\">"
            f"{_text(problem.difficulty)} | {problem.frequency:.0f}%</font>",
            _text(", ".join(problem.topics)),
        )
        for index, problem in enumerate(prep.leetcode)
    ]


def _concept_items(prep: PrepOut) -> list[Flowable]:
    ordered = sorted(prep.concepts, key=lambda concept: concept.priority != "core")
    return [
        CheckItem(
            f"concept_{index}",
            f"<b>{_text(concept.concept)}</b> &nbsp;"
            f"<font size=8.5 color=\"#52525b\">[{concept.priority}]</font>",
            _text(concept.why),
        )
        for index, concept in enumerate(ordered)
    ]


def _question_items(prep: PrepOut) -> list[Flowable]:
    items: list[Flowable] = []
    for index, question in enumerate(prep.questions):
        source = _link(question.source_url, question.source_title or question.source_url)
        unverified = " (unverified)" if question.unverified else ""
        items.append(
            CheckItem(
                f"q_{index}",
                f"{_text(question.question)}",
                f"{_text(question.kind.replace('_', ' '))} | {source}{unverified}",
            )
        )
    return items


def _credits() -> Paragraph:
    sources = ", ".join(_link(url, name) for name, url in DATASET_CREDITS.items())
    return Paragraph(f"Problem lists from {sources}.", DETAIL)


def _page_number(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(MUTED)
    canvas.drawCentredString(LETTER[0] / 2, 0.5 * inch, f"Page {doc.page}")
    canvas.restoreState()


def _header(prep: PrepOut, job: Job, resume_label: str) -> list[Flowable]:
    generated = f"Generated {prep.updated_at:%Y-%m-%d}"
    if prep.provider:
        generated += f" by {prep.provider}" + (f" / {prep.model}" if prep.model else "")
    return [
        Paragraph(_text(f"Interview prep: {job.company_name} — {job.title}"), TITLE),
        Paragraph(_text(f"Resume: {resume_label}"), BODY),
        Paragraph(_text(generated), DETAIL),
        Paragraph(_link(job.canonical_url, "Job posting"), BODY),
    ]


def prep_to_pdf(prep: PrepOut, job: Job, resume_label: str) -> bytes:
    story: list[Flowable] = _header(prep, job, resume_label)
    story += _section("Focus for this resume", _focus_items(prep))
    story += _section("LeetCode", _leetcode_items(prep))
    story += _section("Concepts", _concept_items(prep))
    story += _section("Likely questions", _question_items(prep))
    story += _section("Notes", [Paragraph(_text(note), BULLET, bulletText="•") for note in prep.notes])
    if prep.leetcode:
        story += [Spacer(1, 14), _credits()]
    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=LETTER,
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
        topMargin=0.8 * inch,
        bottomMargin=0.8 * inch,
        title=_text(f"Interview prep - {job.company_name} - {job.title}"),
    ).build(story, onFirstPage=_page_number, onLaterPages=_page_number)
    return buffer.getvalue()
