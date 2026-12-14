import hashlib
import io
import re
from pathlib import Path
from zipfile import BadZipFile

from roleradar.resumes.latex import latex_to_text
from roleradar.resumes.markdown import markdown_to_text

SUPPORTED_TYPES = {"pdf", "tex", "md", "txt"}
SAMPLE_TYPES = SUPPORTED_TYPES | {"docx"}

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
    "\u00a0": " ",
    "\u00ad": "",
    "\u200b": "",
}
_LIGATURE_TABLE = str.maketrans(_LIGATURES)
_HYPHEN_BREAK = re.compile(r"(?<=[A-Za-z])-\n[ \t]*(?=[a-z])")


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def extract_text(filename: str, data: bytes, allowed: set[str] = SUPPORTED_TYPES) -> str:
    """Return clean plain text for a .pdf/.tex/.md/.txt resume, preserving technical tokens."""
    file_type = Path(filename).suffix.lower().lstrip(".")
    if file_type not in allowed:
        raise ValueError(f"unsupported document type .{file_type}")
    if file_type == "pdf":
        text = _pdf_to_text(data)
    elif file_type == "docx":
        text = _docx_to_text(data)
    else:
        raw = decode_text(data)
        text = {"tex": latex_to_text, "md": markdown_to_text}.get(file_type, lambda s: s)(raw)
    text = _tidy(text.translate(_LIGATURE_TABLE))
    if not text:
        raise ValueError("no text could be extracted")
    return text


def decode_text(data: bytes) -> str:
    if b"\x00" in data:
        raise ValueError("file looks binary, not text")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _pdf_to_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [_page_text(page) for page in reader.pages]
    except (PyPdfError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"unreadable PDF: {e}") from e
    text = "\n\n".join(pages).translate(_LIGATURE_TABLE)
    text = _HYPHEN_BREAK.sub("", text)
    if not text.strip():
        raise ValueError("PDF has no extractable text (scanned image?)")
    return text


def _docx_to_text(data: bytes) -> str:
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        paragraphs = [p.text.strip() for p in Document(io.BytesIO(data)).paragraphs]
    except (PackageNotFoundError, BadZipFile, KeyError) as e:
        raise ValueError(f"unreadable DOCX: {e}") from e
    return "\n\n".join(p for p in paragraphs if p)


def _page_text(page) -> str:
    try:
        text = page.extract_text(extraction_mode="layout")
    except Exception:  # noqa: BLE001 - layout mode is best effort; plain mode is the fallback
        text = ""
    if not text.strip():
        text = page.extract_text() or ""
    return "\n".join(re.sub(r"[ \t]{2,}", "  ", line).strip() for line in text.splitlines())


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
