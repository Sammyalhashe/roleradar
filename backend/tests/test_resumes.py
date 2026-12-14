import io
from pathlib import Path

import pytest

from roleradar.resumes import SAMPLE_TYPES, content_hash, extract_text

FIXTURES = Path(__file__).parent / "fixtures" / "resumes"
TECH_TOKENS = [
    "C++20/23",
    "-Wstrict-aliasing",
    "std::jthread",
    "C#",
    "Node.js",
    "std::atomic<T>",
    "memory_order_acquire",
]


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _make_pdf(lines: list[str]) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    y = 740
    for line in lines:
        pdf.drawString(72, y, line)
        y -= 16
    pdf.save()
    return buf.getvalue()


@pytest.mark.parametrize("name", ["resume.tex", "resume.md", "resume.txt"])
def test_text_formats_preserve_technical_tokens(name):
    text = extract_text(name, _fixture(name))
    for token in TECH_TOKENS:
        assert token in text, f"{token!r} missing from {name}: {text}"


def test_pdf_preserves_tokens_and_rejoins_hyphenation():
    lines = [
        "Jane Q. Engineer - Staff Software Engineer",
        "Built lock-free pub/sub in C++20/23 using std::jthread and std::atomic<T>",
        "with memory_order_acquire; fixed -Wstrict-aliasing bugs; shipped C# and Node.js SDKs",
        "Owned low-latency market data infra-",
        "structure across three regions",
    ]
    text = extract_text("resume.pdf", _make_pdf(lines))
    for token in TECH_TOKENS:
        assert token in text
    assert "infrastructure" in text
    assert "lock-free" in text and "low-latency" in text


def test_tex_strips_preamble_comments_and_macros():
    text = extract_text("resume.tex", _fixture("resume.tex"))
    assert "documentclass" not in text and "usepackage" not in text and "newcommand" not in text
    assert "internal note" not in text and "Jake's template" not in text
    assert "\\" not in text and "{" not in text and "}" not in text and "$" not in text
    assert "Acme Trading & Co. | Jan 2020 – Present | Staff Software Engineer | New York, NY" in text
    assert "github.com/janeq" in text and "jane@example.com" in text
    assert "40%" in text and "#1 on-call" in text
    assert "SDKs for 300+" in text
    assert "- Languages: C++, Python, Cython, C#" in text
    assert "gdb" in text


def test_markdown_strips_markup_keeps_text():
    text = extract_text("resume.md", _fixture("resume.md"))
    assert text.startswith("Jane Q. Engineer")
    assert "**" not in text and "`" not in text and "](" not in text and "##" not in text
    assert "Staff Software Engineer · github.com/janeq" in text
    assert "Acme Trading & Co. — Jan 2020 – Present" in text
    assert "- Built lock-free pub/sub in C++20/23" in text
    assert "SDKs to 300+ internal" in text
    assert "---" not in text


def test_txt_decodes_utf8_and_falls_back():
    assert "résumé" in extract_text("resume.txt", _fixture("resume.txt"))
    assert extract_text("cv.txt", "café".encode("cp1252")) == "café"
    assert extract_text("cv.txt", "ﬁxed eﬀort".encode()) == "fixed effort"


def test_unparseable_inputs_raise_value_error():
    with pytest.raises(ValueError):
        extract_text("resume.pdf", b"%PDF-1.4 garbage")
    with pytest.raises(ValueError):
        extract_text("resume.pdf", _make_pdf([]))
    with pytest.raises(ValueError):
        extract_text("resume.txt", b"\x00\x01\x02binary")
    with pytest.raises(ValueError):
        extract_text("resume.docx", b"hello")
    with pytest.raises(ValueError):
        extract_text("resume.md", b"   \n\n")


def test_content_hash_is_stable():
    assert content_hash("abc") == content_hash("abc") != content_hash("abd")


def _make_docx(*paragraphs: str) -> bytes:
    from docx import Document

    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_is_extracted_only_when_the_caller_allows_it():
    data = _make_docx("Dear Team,", "", "I ship C++20/23 systems.")
    assert extract_text("letter.docx", data, allowed=SAMPLE_TYPES) == "Dear Team,\n\nI ship C++20/23 systems."
    with pytest.raises(ValueError):
        extract_text("letter.docx", data)


def test_corrupt_docx_raises_value_error():
    with pytest.raises(ValueError):
        extract_text("letter.docx", b"not a zip", allowed=SAMPLE_TYPES)
    with pytest.raises(ValueError):
        extract_text("letter.docx", _make_docx(), allowed=SAMPLE_TYPES)
