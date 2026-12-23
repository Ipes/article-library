"""Turn a research-article PDF into sections and searchable chunks.

Every chunk keeps the position of each line it was built from (page, bounding
box in PDF user space, and character offsets into the chunk text) so that any
span of a chunk can later be highlighted on the original page.
"""

import re
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP

TARGET_WORDS = 200
MAX_WORDS = 320

KNOWN_HEADINGS = {
    "abstract", "summary", "introduction", "background", "related work", "related works",
    "literature review", "theory", "methods", "method", "methodology", "materials and methods",
    "methods and materials", "material and methods", "experimental", "experimental section",
    "experimental setup", "experiments", "experimental results", "results", "findings",
    "results and discussion", "discussion", "analysis", "evaluation", "conclusion", "conclusions",
    "concluding remarks", "summary and conclusions", "conclusions and future work", "future work",
    "limitations", "acknowledgments", "acknowledgements", "acknowledgment", "acknowledgement",
    "funding", "author contributions", "competing interests", "conflict of interest",
    "conflicts of interest", "declaration of competing interest", "data availability",
    "code availability", "supplementary material", "supplementary information",
    "supporting information", "appendix", "appendices", "references", "bibliography",
    "literature cited", "works cited", "reference list", "references and notes", "keywords",
    "significance", "highlights", "graphical abstract", "online methods", "star methods",
}
REFERENCE_HEADINGS = {
    "references", "bibliography", "literature cited", "works cited", "reference list", "references and notes",
}

CAPTION_RE = re.compile(
    r"^(?P<label>(?:supplementary\s+|extended\s+data\s+)?(?:fig\.?|figure|table|tab\.|scheme|chart|plate|box)"
    r"\s*S?\d+[a-zA-Z]?)(?P<punct>\s*[.:|—–\-]|\s+(?=[A-Z]))?",
    re.IGNORECASE,
)
NUMBERED_RE = re.compile(
    r"^(?P<num>(?:\d{1,2}\.)*\d{1,2}\.?|[IVX]{1,6}\.|[A-H](?:\.\d{1,2})*\.?)\s+(?P<rest>\S.*)$"
)
ABSTRACT_RUNIN_RE = re.compile(r"^(abstract|summary)\s*[—–:.\-]\s*\S", re.IGNORECASE)


@dataclass
class Line:
    page: int  # 0-based
    bbox: tuple[float, float, float, float]  # PDF user space (y up)
    top: float  # MuPDF space (y down), for layout heuristics
    bottom: float
    x0: float
    x1: float
    text: str
    size: float
    bold: bool
    first_bold: bool


@dataclass
class Section:
    idx: int
    level: int
    title: str
    path: str
    page_start: int  # 1-based
    page_end: int
    kind: str = "body"


@dataclass
class Chunk:
    kind: str  # text | caption
    section_idx: int
    text: str
    positions: list
    page_start: int  # 1-based
    page_end: int
    label: str = ""


@dataclass
class ParsedPDF:
    page_count: int
    title: str
    sections: list[Section]
    chunks: list[Chunk]
    abstract: str
    first_page_text: str
    pdf_metadata: dict = field(default_factory=dict)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", text.lower())).strip()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("­", "")).strip()


def _is_bold(span: dict) -> bool:
    font = span.get("font", "").lower()
    return bool(span["flags"] & pymupdf.TEXT_FONT_BOLD) or any(
        k in font for k in ("bold", "black", "heavy", "semibold", "-medi", "demi")
    )


def _page_blocks(page: pymupdf.Page, pno: int) -> list[list[Line]]:
    """Text blocks of a page as lists of visual lines (same-row pieces merged)."""
    to_pdf = ~page.transformation_matrix
    area = abs(page.rect)
    images = [
        pymupdf.Rect(info["bbox"])
        for info in page.get_image_info()
        if abs(pymupdf.Rect(info["bbox"])) > 0.02 * area
    ]
    blocks = []
    for b in page.get_text("dict", flags=TEXT_FLAGS)["blocks"]:
        if b.get("type") != 0:
            continue
        rows: list[dict] = []
        for ln in b["lines"]:
            dx, dy = ln["dir"]
            if dx < 0.95 or abs(dy) > 0.05:  # vertical or rotated text (margins, axis labels)
                continue
            spans = [s for s in ln["spans"] if s["text"].strip()]
            if not spans:
                continue
            rect = pymupdf.Rect(ln["bbox"])
            if any(img.contains(pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)) for img in images):
                continue
            text = "".join(s["text"] for s in ln["spans"])
            nchars = sum(len(s["text"].strip()) for s in spans)
            bold_chars = sum(len(s["text"].strip()) for s in spans if _is_bold(s))
            size = max(spans, key=lambda s: len(s["text"].strip()))["size"]
            prev = rows[-1] if rows else None
            overlap = (min(prev["rect"].y1, rect.y1) - max(prev["rect"].y0, rect.y0)) if prev else 0
            if prev and overlap > 0.5 * min(prev["rect"].height, rect.height) and rect.x0 >= prev["rect"].x1 - 2:
                sep = "" if prev["text"].endswith(" ") or text.startswith(" ") else " "
                prev["text"] += sep + text
                prev["rect"] |= rect
                prev["nchars"] += nchars
                prev["bold_chars"] += bold_chars
                prev["size"] = max(prev["size"], size)
            else:
                rows.append(
                    {
                        "rect": rect, "text": text, "nchars": nchars, "bold_chars": bold_chars,
                        "size": size, "first_bold": _is_bold(spans[0]),
                    }
                )
        lines = []
        for r in rows:
            text = _clean(r["text"])
            if not text:
                continue
            rect = r["rect"]
            pdf_rect = rect * to_pdf
            lines.append(
                Line(
                    page=pno,
                    bbox=tuple(round(v, 1) for v in (pdf_rect.x0, pdf_rect.y0, pdf_rect.x1, pdf_rect.y1)),
                    top=rect.y0, bottom=rect.y1, x0=rect.x0, x1=rect.x1,
                    text=text, size=round(r["size"], 1),
                    bold=r["bold_chars"] >= 0.8 * max(r["nchars"], 1),
                    first_bold=r["first_bold"],
                )
            )
        if lines:
            blocks.append(lines)
    return blocks


def _margin_key(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower()).strip()


def _find_running_headers(pages: list[list[list[Line]]], heights: list[float]) -> set[str]:
    counts: Counter = Counter()
    for blocks, h in zip(pages, heights):
        seen = set()
        for blk in blocks:
            for ln in blk:
                if ln.top < 0.09 * h or ln.bottom > 0.91 * h:
                    seen.add(_margin_key(ln.text))
        counts.update(seen)
    threshold = max(2, int(0.3 * len(pages)))
    return {k for k, c in counts.items() if c >= threshold}


PAGE_NUMBER_RE = re.compile(r"^(page\s*)?#(\s*(of|/)\s*#)?$|^[ivxlc]+$", re.IGNORECASE)


class _Builder:
    """Accumulates paragraphs into chunks, splitting at section boundaries."""

    def __init__(self):
        self.chunks: list[Chunk] = []
        self.items: list[tuple[Line, bool]] = []  # (line, starts_paragraph)
        self.words = 0
        self.section_idx = 0

    def set_section(self, idx: int):
        self.flush()
        self.section_idx = idx

    def add_paragraph(self, lines: list[Line]):
        words = sum(len(ln.text.split()) for ln in lines)
        if self.items and self.words + words > MAX_WORDS:
            self.flush()
        if words <= MAX_WORDS:
            self._extend(lines)
            if self.words >= TARGET_WORDS:
                self.flush()
            return
        # Long paragraph: cut at line boundaries, preferably after a sentence end.
        start, count = 0, 0
        for i, ln in enumerate(lines):
            count += len(ln.text.split())
            sentence_end = ln.text.rstrip().endswith((".", "?", "!", ".)", ".]"))
            if (count >= TARGET_WORDS and sentence_end) or count >= MAX_WORDS or i == len(lines) - 1:
                self._extend(lines[start : i + 1], continuing=start > 0)
                self.flush()
                start, count = i + 1, 0

    def _extend(self, lines: list[Line], continuing: bool = False):
        for j, ln in enumerate(lines):
            self.items.append((ln, j == 0 and not continuing))
        self.words += sum(len(ln.text.split()) for ln in lines)

    def add_caption(self, lines: list[Line], label: str):
        text, positions = assemble([(ln, False) for ln in lines])
        self.chunks.append(
            Chunk("caption", self.section_idx, text, positions, lines[0].page + 1, lines[-1].page + 1, label)
        )

    def flush(self):
        if not self.items:
            return
        text, positions = assemble(self.items)
        pages = [ln.page for ln, _ in self.items]
        self.chunks.append(Chunk("text", self.section_idx, text, positions, min(pages) + 1, max(pages) + 1))
        self.items, self.words = [], 0


def assemble(items: list[tuple[Line, bool]]) -> tuple[str, list]:
    """Join lines into text (de-hyphenating line breaks) and record where each line lives."""
    parts: list[str] = []
    positions = []
    n = 0
    joined_prev = False
    for i, (ln, para_start) in enumerate(items):
        if i > 0:
            sep = "\n\n" if para_start else ("" if joined_prev else " ")
            parts.append(sep)
            n += len(sep)
        t = ln.text
        joined_prev = False
        nxt = items[i + 1] if i + 1 < len(items) else None
        if nxt and not nxt[1] and len(t) > 2 and t.endswith("-") and t[-2].isalpha() and nxt[0].text[:1].islower():
            t = t[:-1]
            joined_prev = True
        positions.append([ln.page, *ln.bbox, n, n + len(t)])
        parts.append(t)
        n += len(t)
    return "".join(parts), positions


def _toc_index(doc: pymupdf.Document) -> dict[int, list[tuple[str, int]]]:
    toc = doc.get_toc(simple=True)
    if len(toc) < 3:
        return {}
    index: dict[int, list[tuple[str, int]]] = {}
    for level, title, page in toc:
        m = NUMBERED_RE.match(title.strip())
        core = _norm(m.group("rest") if m else title)
        if core:
            for p in (page - 2, page - 1, page):  # TOC pages are 1-based; allow ±1 page
                index.setdefault(p, []).append((core, level))
    return index


def _numbering_level(num: str) -> int:
    num = num.rstrip(".")
    if re.fullmatch(r"[IVX]+", num):
        return 1
    return num.count(".") + 1


def parse_pdf(path: str) -> ParsedPDF:
    doc = pymupdf.open(path)
    pages = [_page_blocks(page, pno) for pno, page in enumerate(doc)]
    heights = [page.rect.height for page in doc]
    running = _find_running_headers(pages, heights)

    sizes: Counter = Counter()
    for blocks in pages:
        for blk in blocks:
            for ln in blk:
                sizes[round(ln.size * 2) / 2] += len(ln.text)
    body = sizes.most_common(1)[0][0] if sizes else 10.0

    toc = _toc_index(doc)

    # Title: the largest text in the top part of page 1.
    title_lines: list[Line] = []
    if pages and pages[0]:
        first = [ln for blk in pages[0] for ln in blk if ln.top < 0.6 * heights[0] and len(ln.text) > 3]
        if first:
            tsize = max(ln.size for ln in first)
            if tsize >= body + 1.5:
                title_lines = [ln for ln in first if ln.size >= tsize - 0.3]
    title = _clean(" ".join(ln.text for ln in title_lines))
    title_ids = {id(ln) for ln in title_lines}

    sections = [Section(0, 0, "Front matter", "Front matter", 1, 1)]
    stack: list[Section] = []
    builder = _Builder()
    roman_top = False
    seen_heading = False

    def start_section(level: int, heading: str, page: int):
        nonlocal roman_top
        while stack and stack[-1].level >= level:
            stack.pop()
        path = " › ".join([s.title for s in stack] + [heading])
        kind = "references" if _norm(_strip_number(heading)) in REFERENCE_HEADINGS else "body"
        sec = Section(len(sections), level, heading, path, page + 1, page + 1, kind)
        sections.append(sec)
        stack.append(sec)
        builder.set_section(sec.idx)

    def heading_level(ln: Line) -> int | None:
        nonlocal roman_top
        t = ln.text
        if len(t) < 2 or len(t) > 140 or len(t.split()) > 16 or CAPTION_RE.match(t) and _caption_ok(ln):
            return None
        m = NUMBERED_RE.match(t)
        core = m.group("rest") if m else t
        if not re.search(r"[A-Za-z]{2}", core) or not (core[0].isupper() or core[0].isdigit()):
            return None
        if core.rstrip().endswith((",", ";")) or (core.endswith(".") and not core.isupper() and len(core.split()) > 3):
            return None
        norm = _norm(core)
        larger = ln.size >= body + 0.9
        emphasized = ln.bold or larger or (core.isupper() and len(core) > 3)
        if toc:
            for entry, level in toc.get(ln.page, []):
                if norm == entry or (len(norm) >= 8 and entry.startswith(norm) and len(norm) >= 0.5 * len(entry)):
                    return level
        known = norm in KNOWN_HEADINGS or norm.startswith(("appendix ", "supplementary "))
        if known and (emphasized or len(t.split()) <= 3 and ln.size >= body - 0.5):
            return _numbering_level(m.group("num")) if m else 1
        if toc:
            return None
        if m and emphasized and ln.size >= body - 0.6:
            num = m.group("num").rstrip(".")
            if re.fullmatch(r"[IVX]+", num):
                roman_top = True
                return 1
            if re.fullmatch(r"[A-H](\.\d+)*", num):
                return 2 if roman_top else num.count(".") + 1
            return _numbering_level(num)
        if larger and ln.bold and not t.endswith("."):
            return 1 if ln.size >= body + 2 else 2
        return None

    for pno, blocks in enumerate(pages):
        h = heights[pno]
        for blk in blocks:
            lines = [
                ln for ln in blk
                if not ((ln.top < 0.09 * h or ln.bottom > 0.91 * h)
                        and (_margin_key(ln.text) in running or PAGE_NUMBER_RE.match(_margin_key(ln.text))))
            ]
            if not lines:
                continue
            if pno == 0 and not seen_heading and any(id(ln) in title_ids for ln in lines):
                lines = [ln for ln in lines if id(ln) not in title_ids]
                if not lines:
                    continue
            first = lines[0]
            cap = CAPTION_RE.match(first.text)
            if cap and _caption_ok(first):
                label = _caption_label(cap.group("label"))
                builder.add_caption(lines, label)
                continue
            avg_size = sum(ln.size for ln in lines) / len(lines)
            if avg_size < 0.72 * body:  # labels inside figures, tiny footnote markers
                continue
            lvl = heading_level(first)
            if lvl is not None:
                heading_lines = [first]
                rest = lines[1:]
                # A heading can wrap onto a second line with the same style.
                while rest and len(heading_lines) < 3 and rest[0].bold == first.bold and abs(rest[0].size - first.size) < 0.3 \
                        and (first.bold or first.size >= body + 0.9) and not NUMBERED_RE.match(rest[0].text) \
                        and len(rest[0].text.split()) <= 12 and not rest[0].text.endswith("."):
                    heading_lines.append(rest.pop(0))
                seen_heading = True
                start_section(lvl, _clean(" ".join(ln.text for ln in heading_lines)), pno)
                lines = rest
                if not lines:
                    continue
            elif ABSTRACT_RUNIN_RE.match(first.text) and not any(_norm(s.title) == "abstract" for s in sections):
                seen_heading = True
                start_section(1, "Abstract", pno)
            elif sum(len(ln.text.split()) for ln in lines) <= 4 and not lines[-1].text.endswith((".", "?", "!", ":")):
                continue  # stray labels inside vector figures ("relu", "weight layer", axis ticks)
            current = sections[builder.section_idx]
            current.page_end = max(current.page_end, lines[-1].page + 1)
            if current.kind == "references":
                continue
            builder.add_paragraph(lines)
    builder.flush()

    for c in builder.chunks:
        sec = sections[c.section_idx]
        sec.page_end = max(sec.page_end, c.page_end)

    abstract = ""
    for s in sections:
        if _norm(_strip_number(s.title)) == "abstract":
            abstract = "\n\n".join(c.text for c in builder.chunks if c.section_idx == s.idx and c.kind == "text")
            break
    if not abstract:
        abstract = next((c.text for c in builder.chunks if c.kind == "text" and len(c.text) > 400), "")

    return ParsedPDF(
        page_count=doc.page_count,
        title=title,
        sections=sections,
        chunks=builder.chunks,
        abstract=abstract[:3000],
        first_page_text=doc[0].get_text() if doc.page_count else "",
        pdf_metadata={**(doc.metadata or {}), "xmp": doc.get_xml_metadata() or ""},
    )


def _strip_number(title: str) -> str:
    m = NUMBERED_RE.match(title)
    return m.group("rest") if m else title


def _caption_ok(ln: Line) -> bool:
    m = CAPTION_RE.match(ln.text)
    if not m:
        return False
    punct = (m.group("punct") or "").strip()
    return bool(punct) or ln.first_bold


def _caption_label(raw: str) -> str:
    label = re.sub(r"\s+", " ", raw.strip())
    label = re.sub(r"^fig(?:ure)?\.?\s*", "Figure ", label, flags=re.IGNORECASE)
    label = re.sub(r"^tab\.\s*", "Table ", label, flags=re.IGNORECASE)
    return label[0].upper() + label[1:]


SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])[\"'”’)\]]*\s+(?=[\"“(\[]?[A-Z0-9])")
ABBREVIATION_RE = re.compile(
    r"(?:^|[\s(\[])(?:e\.g|i\.e|et al|etc|figs?|eqs?|refs?|vs|cf|approx|resp|no|vol|sec|tab|dr|prof|st|al|pp|ca)\.$",
    re.IGNORECASE,
)


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans (start, end) in `text`; very short pieces are merged into neighbours."""
    spans = []
    start = 0
    for m in SENTENCE_BOUNDARY.finditer(text):
        before = text[max(0, m.start() - 12) : m.start()]
        if ABBREVIATION_RE.search(before) or re.search(r"(^|\s)[A-Z]\.$", before):
            continue  # "e.g.", "Fig. 2", initials like "A. Smith"
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(text)))
    merged: list[list[int]] = []
    for s, e in spans:
        if e - s <= 0:
            continue
        if merged and (e - s < 25 or merged[-1][1] - merged[-1][0] < 25):
            merged[-1][1] = e
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged if text[s:e].strip()]


def spans_to_rects(positions: list, start: int, end: int) -> list[list]:
    """Map a character span of a chunk to [page, x0, y0, x1, y1] rectangles."""
    rects = []
    for page, x0, y0, x1, y1, ls, le in positions:
        s, e = max(start, ls), min(end, le)
        if s >= e:
            continue
        span = max(le - ls, 1)
        rects.append([page, round(x0 + (x1 - x0) * (s - ls) / span, 1), y0,
                      round(x0 + (x1 - x0) * (e - ls) / span, 1), y1])
    return rects
