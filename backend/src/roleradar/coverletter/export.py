import io
import re

from docx import Document
from fpdf import FPDF

_ASCII_PUNCTUATION = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "--",
        "…": "...",
        " ": " ",
    }
)
_BLANK_LINE = re.compile(r"\n\s*\n")
PDF_LINE_HEIGHT_MM = 6


def _paragraphs(body: str) -> list[str]:
    return [block.strip() for block in _BLANK_LINE.split(body.replace("\r\n", "\n")) if block.strip()]


def latin1_safe(text: str) -> str:
    """The core PDF fonts only cover Latin-1; map common typography to ASCII and the rest to '?'."""
    return text.translate(_ASCII_PUNCTUATION).encode("latin-1", errors="replace").decode("latin-1")


def to_docx(body: str, name: str) -> bytes:
    doc = Document()
    doc.core_properties.title = name
    for paragraph in _paragraphs(body):
        doc.add_paragraph(paragraph)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def to_pdf(body: str) -> bytes:
    pdf = FPDF(format="Letter")
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for paragraph in _paragraphs(latin1_safe(body)):
        pdf.multi_cell(0, PDF_LINE_HEIGHT_MM, paragraph, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(PDF_LINE_HEIGHT_MM)
    return bytes(pdf.output())
