"""Bibliographic metadata: identifiers from the PDF, optional Crossref/arXiv lookup."""

import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx

from . import config
from .pdfparse import ParsedPDF

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>{}]+)", re.IGNORECASE)
ARXIV_RE = re.compile(r"arXiv:\s?(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
USER_AGENT = "articledb/0.1 (personal research library)"


def _clean_doi(doi: str) -> str:
    return doi.rstrip(".,;:)]}'\"").lower()


def find_identifiers(parsed: ParsedPDF) -> tuple[str | None, str | None]:
    meta = parsed.pdf_metadata
    sources = [meta.get("subject") or "", meta.get("keywords") or "", meta.get("xmp") or "", parsed.first_page_text]
    doi = None
    for src in sources:
        m = DOI_RE.search(src)
        if m:
            doi = _clean_doi(m.group(1))
            break
    m = ARXIV_RE.search(parsed.first_page_text) or ARXIV_RE.search(meta.get("xmp") or "")
    arxiv_id = m.group(1) if m else None
    return doi, arxiv_id


def crossref_lookup(doi: str) -> dict:
    resp = httpx.get(f"https://api.crossref.org/works/{doi}", headers={"User-Agent": USER_AGENT}, timeout=10)
    resp.raise_for_status()
    msg = resp.json()["message"]
    authors = [
        " ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name", "")
        for a in msg.get("author", [])
    ]
    year = None
    for key in ("published-print", "published-online", "issued", "created"):
        parts = (msg.get(key) or {}).get("date-parts") or [[None]]
        if parts[0] and parts[0][0]:
            year = parts[0][0]
            break
    return {
        "title": _first(msg.get("title")),
        "authors": [a for a in authors if a],
        "year": year,
        "journal": _first(msg.get("container-title")),
    }


def arxiv_lookup(arxiv_id: str) -> dict:
    resp = httpx.get(
        "https://export.arxiv.org/api/query", params={"id_list": arxiv_id},
        headers={"User-Agent": USER_AGENT}, timeout=10, follow_redirects=True,
    )
    resp.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    entry = ET.fromstring(resp.text).find("a:entry", ns)
    if entry is None or entry.find("a:title", ns) is None:
        return {}
    published = entry.findtext("a:published", default="", namespaces=ns)
    return {
        "title": re.sub(r"\s+", " ", entry.findtext("a:title", default="", namespaces=ns)).strip(),
        "authors": [a.findtext("a:name", default="", namespaces=ns) for a in entry.findall("a:author", ns)],
        "year": int(published[:4]) if published[:4].isdigit() else None,
        "journal": entry.findtext("arxiv:journal_ref", default="", namespaces=ns) or "arXiv",
        "doi": entry.findtext("arxiv:doi", default="", namespaces=ns) or None,
    }


def _first(value):
    return value[0] if isinstance(value, list) and value else value or None


def guess_year(parsed: ParsedPDF) -> int | None:
    text = parsed.first_page_text
    this_year = date.today().year
    near = re.findall(r"(?:©|\(c\)|copyright|published|accepted|received|proceedings|conference)[^\n]{0,60}?\b(19[5-9]\d|20\d\d)\b",
                      text, re.IGNORECASE)
    years = [int(y) for y in near if int(y) <= this_year + 1]
    if years:
        return max(years)
    years = [int(y) for y in YEAR_RE.findall(text) if int(y) <= this_year + 1]
    if years:
        return max(set(years), key=lambda y: (years.count(y), y))
    created = (parsed.pdf_metadata.get("creationDate") or "")[2:6]
    return int(created) if created.isdigit() else None


def build_metadata(parsed: ParsedPDF, filename: str) -> dict:
    meta_title = (parsed.pdf_metadata.get("title") or "").strip()
    if len(meta_title) < 8 or re.search(r"\.(pdf|docx?|tex)$|^microsoft word|^untitled", meta_title, re.IGNORECASE):
        meta_title = ""
    meta_author = (parsed.pdf_metadata.get("author") or "").strip()
    doi, arxiv_id = find_identifiers(parsed)
    result = {
        "title": parsed.title or meta_title or re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE),
        "authors": [a.strip() for a in re.split(r";|,(?![^()]*\))| and ", meta_author) if a.strip()] if meta_author else [],
        "year": None,
        "journal": None,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "abstract": parsed.abstract,
    }
    online = {}
    if config.ONLINE_METADATA:
        try:
            if doi:
                online = crossref_lookup(doi)
            elif arxiv_id:
                online = arxiv_lookup(arxiv_id)
        except (httpx.HTTPError, ET.ParseError, KeyError, ValueError):
            online = {}
    for key in ("title", "authors", "year", "journal", "doi"):
        if online.get(key):
            result[key] = online[key]
    if not result["year"]:
        result["year"] = guess_year(parsed)
    return result
