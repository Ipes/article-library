"""Citation strings in common styles.

Articles with a (Crossref) DOI are formatted by doi.org content negotiation, which knows the
volume, issue and pages; only the DOI is sent. Everything else — arXiv preprints, articles
without a DOI, or when offline — is formatted locally from the details stored in the library.
"""

import html
import json
import re
import sqlite3
from urllib.parse import quote

from . import config
from .metadata import USER_AGENT
from .webpages import Fetcher, FetchError

MAX_CITATION_BYTES = 200_000

STYLES = {  # key -> (label, CSL style name used by doi.org)
    "apa": ("APA 7", "apa"),
    "acs": ("ACS", "american-chemical-society"),
    "vancouver": ("Vancouver", "elsevier-vancouver"),
    "harvard": ("Harvard", "harvard-cite-them-right"),
    "ieee": ("IEEE", "ieee"),
    "chicago": ("Chicago (author-date)", "chicago-author-date"),
    "bibtex": ("BibTeX", None),
}
PARTICLES = {"van", "von", "de", "der", "den", "del", "della", "di", "da", "du", "dos", "das", "la", "le", "ter", "ten"}


# ---------- names ----------

def split_name(full: str) -> tuple[str, str]:
    """'Aidan N. Gomez' -> ('Aidan N.', 'Gomez'); 'Ludwig van Beethoven' -> ('Ludwig', 'van Beethoven')."""
    full = re.sub(r"\s+", " ", full).strip()
    if "," in full:
        family, given = (p.strip() for p in full.split(",", 1))
        return given, family
    parts = full.split(" ")
    if len(parts) == 1:
        return "", parts[0]
    i = len(parts) - 1
    while i > 1 and parts[i - 1].lower() in PARTICLES:
        i -= 1
    return " ".join(parts[:i]), " ".join(parts[i:])


def initials(given: str, dots: bool = True) -> str:
    """'Aidan N.' -> 'A. N.' (or 'AN'); 'Wen-tau' -> 'W.-T.' (or 'WT')."""
    out = []
    for part in given.replace(".", ". ").split():
        letters = [p[0].upper() for p in part.split("-") if p and p[0].isalpha()]
        if letters:
            out.append("-".join(f"{c}." for c in letters) if dots else "".join(letters))
    return " ".join(out) if dots else "".join(out)


def _join(items: list[str], last_sep: str, sep: str = ", ") -> str:
    if len(items) <= 1:
        return "".join(items)
    return sep.join(items[:-1]) + last_sep + items[-1]


def _end(text: str, mark: str = ".") -> str:
    text = (text or "").strip()
    return text if text.endswith((".", "?", "!")) else text + mark


# ---------- local formatting ----------

def _source(art: dict) -> dict:
    arxiv = art.get("arxiv_id")
    doi = art.get("doi") or (f"10.48550/arXiv.{arxiv}" if arxiv else None)
    journal = art.get("journal")
    preprint = bool(arxiv) and (not journal or journal.lower() == "arxiv")
    return {
        "names": [split_name(a) for a in art.get("authors") or [] if a.strip()],
        "year": str(art["year"]) if art.get("year") else "n.d.",
        "title": (art.get("title") or "Untitled").strip(),
        "journal": "arXiv" if preprint else journal,
        "arxiv": arxiv,
        "preprint": preprint,
        "url": f"https://doi.org/{doi}" if doi else None,
        "doi": doi,
    }


def format_local(art: dict, style: str) -> str:
    s = _source(art)
    names, year, title, journal, url = s["names"], s["year"], s["title"], s["journal"], s["url"]
    if style == "bibtex":
        return _bibtex_local(art, s)

    if style == "apa":
        people = [f"{fam}, {initials(g)}".rstrip(", ") for g, fam in names]
        if len(people) > 20:
            people = people[:19] + ["… " + people[-1]]
            authors = ", ".join(people)
        else:
            authors = _join(people, ", & " if len(people) > 2 else " & ")
        venue = f" {journal}." if journal else ""
        number = f" (arXiv:{s['arxiv']})" if s["preprint"] else ""
        return " ".join(filter(None, [f"{authors} ({year}).", _end(title + number), venue.strip(), url]))

    if style == "acs":
        authors = "; ".join(f"{fam}, {initials(g)}".rstrip(", ") for g, fam in names)
        venue = f"{journal} {year}" if journal else year
        if s["preprint"]:
            venue += f", arXiv:{s['arxiv']}"
        return " ".join(filter(None, [_end(authors) if authors else "", _end(title), f"{venue}.", url]))

    if style == "vancouver":
        people = [f"{fam} {initials(g, dots=False)}".strip() for g, fam in names]
        authors = ", ".join(people[:6]) + (", et al" if len(people) > 6 else "")
        venue = f"arXiv:{s['arxiv']} [Preprint]. {year}" if s["preprint"] else f"{journal or ''} {year}".strip()
        return " ".join(filter(None, [_end(authors) if authors else "", _end(title), _end(venue), url]))

    if style == "harvard":
        people = [f"{fam}, {initials(g, dots=True).replace(' ', '')}".rstrip(", ") for g, fam in names]
        authors = f"{people[0]} et al." if len(people) >= 4 else _join(people, " and ")
        venue = f"{journal} [Preprint]" if s["preprint"] else journal
        parts = [f"{authors} ({year}) ‘{title}’" + (f", {venue}." if venue else ".")]
        if url:
            parts.append(f"Available at: {url}.")
        return " ".join(parts)

    if style == "ieee":
        people = [f"{initials(g)} {fam}".strip() for g, fam in names]
        authors = f"{people[0]} et al." if len(people) > 6 else _join(people, ", and " if len(people) > 2 else " and ")
        venue = f"arXiv:{s['arxiv']}" if s["preprint"] else journal
        tail = ", ".join(filter(None, [venue, year if year != "n.d." else ""]))
        doi = f", doi: {s['doi']}" if s["doi"] else ""
        return f"{authors}, “{_end(title, ',')}” {tail}{doi}."

    if style == "chicago":
        people = [f"{fam}, {g}".rstrip(", ") if i == 0 else f"{g} {fam}".strip() for i, (g, fam) in enumerate(names)]
        if len(people) > 10:
            people = people[:7] + ["et al"]
            authors = ", ".join(people)
        else:
            authors = _join(people, ", and " if len(people) > 2 else " and ")
        return " ".join(filter(None, [_end(authors) if authors else "", f"{year}.", f"“{_end(title)}”",
                                      _end(journal) if journal else "", _end(url) if url else ""]))

    raise ValueError(f"Unknown citation style: {style}")


def _bibtex_key(art: dict, names: list[tuple[str, str]]) -> str:
    family = re.sub(r"[^a-z]", "", (names[0][1] if names else "anon").lower()) or "anon"
    word = next((w for w in re.findall(r"[a-z]+", (art.get("title") or "").lower()) if len(w) > 3), "")
    return f"{family}{art.get('year') or ''}{word}"


def _bibtex_local(art: dict, s: dict) -> str:
    fields = [
        ("author", " and ".join(f"{fam}, {g}".rstrip(", ") for g, fam in s["names"])),
        ("title", "{" + s["title"] + "}"),
    ]
    if s["preprint"]:
        entry = "misc"
        fields += [("eprint", s["arxiv"]), ("archivePrefix", "arXiv"), ("publisher", "arXiv")]
    else:
        entry = "article"
        fields.append(("journal", s["journal"] or ""))
    fields += [("year", str(art.get("year") or "")), ("doi", s["doi"] or "")]
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@{entry}{{{_bibtex_key(art, s['names'])},\n{body}\n}}"


# ---------- file names ----------

def file_name(art: dict, max_title: int = 100) -> str:
    """'Vaswani et al. - 2017 - Attention Is All You Need.pdf': a name to save the PDF under."""
    families = [split_name(a)[1] for a in art.get("authors") or [] if a.strip()]
    if len(families) > 2:
        authors = f"{families[0]} et al."
    else:
        authors = " and ".join(families)
    title = re.sub(r"\s*:\s*", " - ", (art.get("title") or "").strip())
    title = re.sub(r"\s*[/\\|]\s*", "-", title)  # characters a file name can't hold
    title = re.sub(r'[*?"<>]+', "", title)
    title = re.sub(r"[\s\x00-\x1f]+", " ", title).strip(" .-")
    if len(title) > max_title:
        title = title[:max_title].rsplit(" ", 1)[0].rstrip(" ,;.-")
    name = " - ".join(filter(None, [authors, str(art.get("year") or ""), title]))
    return f"{name or 'article'}.pdf"


# ---------- doi.org ----------

def clean_online(text: str, style: str, art: dict | None = None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    if style == "bibtex":
        return pretty_bibtex(text, art)
    text = re.sub(r"^\s*(\[\d+\]|\(\d+\)|\d+\.)\s*", "", text)  # list numbering: "[1]", "(1)", "1."
    text = re.sub(r"\.\s*Edited by\s*,\s*", ", ", text)  # empty editor field in some Crossref records
    return re.sub(r"\s+", " ", text)


def _split_top_level(body: str) -> list[str]:
    parts, depth, current = [], 0, []
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def pretty_bibtex(text: str, art: dict | None = None) -> str:
    """One field per line, and a readable key (doi.org returns one line with keys like URLs)."""
    m = re.match(r"\s*@(\w+)\s*\{(.*)\}\s*$", text, re.DOTALL)
    if not m:
        return text.strip()
    entry, body = m.groups()
    parts = _split_top_level(body)
    key = parts[0]
    fields = [re.sub(r"\s*=\s*", " = ", p, count=1) for p in parts[1:] if "=" in p]
    if art is not None:
        year = next((m.group(1) for f in fields if (m := re.match(r"year = \{?(\d{4})", f, re.IGNORECASE))), None)
        key = _bibtex_key({**art, "year": year or art.get("year")}, [split_name(a) for a in art.get("authors") or []])
    return f"@{entry}{{{key},\n" + ",\n".join(f"  {f}" for f in fields) + "\n}"


def fetch_online(doi: str, style: str, art: dict | None = None) -> str | None:
    csl = STYLES[style][1]
    accept = "application/x-bibtex" if style == "bibtex" else f"text/x-bibliography; style={csl}; locale=en-US"
    try:  # doi.org sends us on to wherever the DOI's owner says, so fetch it as carefully as a web page
        with Fetcher(seconds=15, user_agent=USER_AGENT) as fetcher:
            data, _, _ = fetcher.get(f"https://doi.org/{quote(doi, safe='/:;()._-')}", accept, MAX_CITATION_BYTES)
    except FetchError:
        return None
    text = data.decode("utf-8", "replace")
    if text.lstrip().startswith(("{", "<!")) or not text.strip():
        return None
    return clean_online(text, style, art)


def get_citation(conn: sqlite3.Connection, article_id: int, style: str) -> dict:
    if style not in STYLES:
        raise ValueError(f"Unknown citation style: {style}")
    row = conn.execute(
        "SELECT id, title, authors, year, journal, doi, arxiv_id FROM articles WHERE id = ?", (article_id,)
    ).fetchone()
    if row is None:
        raise KeyError(article_id)
    art = {**dict(row), "authors": json.loads(row["authors"] or "[]")}
    doi = art["doi"]
    if doi and config.ONLINE_METADATA and not doi.lower().startswith("10.48550/"):
        cached = conn.execute(
            "SELECT text FROM citations WHERE article_id = ? AND style = ?", (article_id, style)
        ).fetchone()
        if cached:
            return {"style": style, "text": cached["text"], "source": "doi"}
        text = fetch_online(doi, style, art)
        if text:
            conn.execute(
                "INSERT OR REPLACE INTO citations(article_id, style, text) VALUES (?, ?, ?)", (article_id, style, text)
            )
            conn.commit()
            return {"style": style, "text": text, "source": "doi"}
    return {"style": style, "text": format_local(art, style), "source": "local"}


def forget(conn: sqlite3.Connection, article_id: int) -> None:
    conn.execute("DELETE FROM citations WHERE article_id = ?", (article_id,))
    conn.commit()
