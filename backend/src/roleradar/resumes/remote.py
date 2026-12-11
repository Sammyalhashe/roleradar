import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from roleradar.ai.tools import BlockedURLError, Fetched, FetchError, fetch_bytes, html_to_text
from roleradar.config import get_settings
from roleradar.resumes import extract_text

log = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENTS_PER_PAGE = 10
TEXT_TYPES = ("md", "tex", "txt")


@dataclass(frozen=True)
class RemoteDoc:
    url: str
    filename: str
    data: bytes
    text: str


def _is_pdf(fetched: Fetched) -> bool:
    return "pdf" in fetched.content_type or fetched.body.startswith(b"%PDF")


def _filename(url: str, file_type: str) -> str:
    parts = urlsplit(url)
    name = Path(parts.path).name
    if Path(name).suffix.lower().lstrip(".") == file_type:
        return name
    return f"{Path(name).stem or parts.hostname or 'resume'}.{file_type}"


def pdf_links(html: str, base_url: str) -> list[str]:
    from selectolax.lexbor import LexborHTMLParser

    found: list[str] = []
    for node in LexborHTMLParser(html).css("embed[src], iframe[src], object[data], a[href]"):
        attrs = node.attributes
        ref = attrs.get("src") or attrs.get("data") or attrs.get("href")
        if not ref:
            continue
        url = urldefrag(urljoin(base_url, ref.strip())).url
        declared_pdf = (attrs.get("type") or "").lower() == "application/pdf"
        if (declared_pdf or urlsplit(url).path.lower().endswith(".pdf")) and url not in found:
            found.append(url)
    return found


def _to_doc(fetched: Fetched, source_url: str) -> RemoteDoc:
    if _is_pdf(fetched):
        filename, data = _filename(source_url, "pdf"), fetched.body
    elif fetched.is_html:
        filename, data = _filename(source_url, "txt"), html_to_text(fetched.text).encode()
    else:
        suffix = Path(urlsplit(source_url).path).suffix.lower().lstrip(".")
        filename, data = _filename(source_url, suffix if suffix in TEXT_TYPES else "txt"), fetched.body
    return RemoteDoc(url=source_url, filename=filename, data=data, text=extract_text(filename, data))


async def _get(client: httpx.AsyncClient, url: str) -> Fetched:
    return await fetch_bytes(
        client, url, get_settings().fetch_allowed_host_ports, max_bytes=MAX_DOCUMENT_BYTES, truncate=False
    )


async def fetch_one(client: httpx.AsyncClient, source_url: str) -> RemoteDoc:
    return await asyncio.to_thread(_to_doc, await _get(client, source_url), source_url)


async def discover(client: httpx.AsyncClient, url: str) -> list[RemoteDoc]:
    """A direct document yields itself; an HTML page yields each PDF it embeds or links, else its own text."""
    page = await _get(client, url)
    if _is_pdf(page) or not page.is_html:
        return [await asyncio.to_thread(_to_doc, page, url)]
    links = pdf_links(page.text, page.url)[:MAX_DOCUMENTS_PER_PAGE]
    if not links:
        return [await asyncio.to_thread(_to_doc, page, url)]
    docs = []
    for link in links:
        try:
            fetched = await _get(client, link)
            if not _is_pdf(fetched):
                raise FetchError(f"{link} is not a PDF ({fetched.content_type or 'unknown type'})")
            docs.append(await asyncio.to_thread(_to_doc, fetched, link))
        except (BlockedURLError, FetchError, ValueError) as e:
            log.warning("skipping linked resume %s: %s", link, e)
    if not docs:
        raise FetchError(f"found {len(links)} PDF link(s) on {url} but none could be read")
    return docs
