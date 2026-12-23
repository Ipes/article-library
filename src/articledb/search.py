"""Hybrid search (FTS5 keywords + vector similarity) and in-article highlights."""

import json
import re
import sqlite3

import numpy as np
import pymupdf

from . import db
from .embed import EmbeddingError, embed, embed_query, sentence_cache
from .ingest import pdf_path
from .pdfparse import spans_to_rects, split_sentences

# Semantic hits are kept when their cosine similarity is at least SEM_MIN and
# within SEM_WINDOW of the best hit for the query.
SEM_MIN = 0.40
SEM_WINDOW = 0.10
RRF_K = 60
# Passage-to-passage similarity (bge-m3): ~0.5 is unrelated text from the same field,
# 0.6-0.7 a related topic, 0.75+ closely matching content, 0.95+ the same text.
SIMILAR_MIN = 0.55
VERBATIM = 0.95

STOPWORDS = set("""
a an and are as at be but by can could did do does for from had has have how i if in into is it its may might
more most no not of on or our so such than that the their them then there these they this those to was we were
what when where which while who whom why will with would you your about above after again against all also am
any because been before being below between both during each few further here just more only other out over own
same should some very what's whats tell show find give paper papers article articles study studies research
de het een en van in op te dat die is zijn met voor niet aan er maar om ook als dan bij of nog wat hoe waar wie
welke deze dit naar uit over door wordt worden kan kunnen heeft hebben
""".split())

TERM_RE = re.compile(r'"([^"]+)"|([\w][\w\-’\']*)', re.UNICODE)


def parse_query(query: str) -> tuple[list[str], list[str]]:
    """Split a query into quoted phrases and significant single terms."""
    phrases, terms = [], []
    for m in TERM_RE.finditer(query):
        if m.group(1):
            p = m.group(1).strip()
            if p:
                phrases.append(p)
        else:
            t = m.group(2).strip("-'’")
            if len(t) >= 3 and t.lower() not in STOPWORDS and t.lower() not in (x.lower() for x in terms):
                terms.append(t)
    return phrases, terms


SUFFIXES = ("ational", "ization", "ations", "ation", "ments", "ment", "ness", "ings", "ing", "ies",
            "ers", "er", "ed", "es", "ly", "al", "s")


def stem(term: str) -> str:
    """Crude stem used for prefix matching ("training" -> "train", "deeper" -> "deep")."""
    t = term.lower()
    for suffix in SUFFIXES:
        if t.endswith(suffix) and len(t) - len(suffix) >= 4:
            return t[: -len(suffix)]
    return t


def item_patterns(phrases: list[str], terms: list[str]) -> list[re.Pattern]:
    """One regex per query item: phrases match literally, terms match words starting with their stem."""
    pats = [r"[\s\-]+".join(re.escape(w) for w in p.split()) for p in phrases]
    pats += [re.escape(stem(t)) + r"\w*" for t in terms]
    return [re.compile(r"(?<!\w)" + p, re.IGNORECASE) for p in pats]


def keyword_match(text: str, phrases: list[str], patterns: list[re.Pattern]) -> bool:
    """A chunk counts as a keyword match when it contains every quoted phrase and
    at least half of all query items (so long questions don't match on one common word)."""
    found = [bool(p.search(text)) for p in patterns]
    if not found or not all(found[: len(phrases)]):
        return False
    n = len(found)
    needed = 1 if n == 1 else min(n, max(2, -(-n // 2)))
    return sum(found) >= needed


def is_exact_query(query: str) -> bool:
    """A query made only of "quoted phrases" asks for exact matches: skip semantic search."""
    return '"' in query and not re.sub(r'"[^"]*"', "", query).strip()


def fts_query(phrases: list[str], terms: list[str]) -> str | None:
    items = phrases + terms
    if not items:
        return None
    return " OR ".join('"' + i.replace('"', '""') + '"' for i in items)


def keyword_regex(phrases: list[str], terms: list[str]) -> re.Pattern | None:
    parts = [r"[\s\-]+".join(re.escape(w) for w in p.split()) for p in phrases]
    parts += [re.escape(stem(t)) + r"\w*" for t in terms]
    if not parts:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(sorted(parts, key=len, reverse=True)) + ")", re.IGNORECASE)


def make_snippet(text: str, kw_re: re.Pattern | None, terms: list[str], max_len: int = 320) -> dict:
    """Pick the most relevant stretch of a chunk and mark keyword matches in it."""
    sentences = split_sentences(text) or [(0, len(text))]
    prefixes = {stem(t)[:5] for t in terms if len(t) >= 4}

    def score(span):
        s = text[span[0] : span[1]].lower()
        kw = len(kw_re.findall(s)) if kw_re else 0
        lex = sum(1 for p in prefixes if p in s)
        return (kw, lex)

    best = max(sentences, key=score) if (kw_re or prefixes) else sentences[0]
    if score(best) == (0, 0):
        best = sentences[0]
    start = best[0]
    end = min(len(text), start + max_len)
    if end < len(text):
        cut = text.rfind(" ", start, end)
        end = cut if cut > start + max_len // 2 else end
    snippet = re.sub(r"\s*\n+\s*", " ", text[start:end])
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    snippet = prefix + snippet + suffix
    marks = [[m.start(), m.end()] for m in kw_re.finditer(snippet)] if kw_re else []
    return {"text": snippet, "marks": marks}


def hybrid(
    conn: sqlite3.Connection,
    query: str,
    article_id: int | None = None,
    k: int = 150,
) -> tuple[list[dict], str | None]:
    """Ranked chunk hits for a query. Returns (hits, semantic_error)."""
    phrases, terms = parse_query(query)
    sem: list[tuple[int, float]] = []
    sem_error = None
    if not is_exact_query(query):
        try:
            qv = embed_query(query)
            sql = "SELECT chunk_id, distance FROM chunks_vec WHERE embedding MATCH ? AND k = ?"
            params: list = [db.serialize(qv), k]
            if article_id is not None:
                sql += " AND article_id = ?"
                params.append(article_id)
            sem = [(r[0], 1.0 - r[1]) for r in conn.execute(sql, params)]
        except EmbeddingError as e:
            sem_error = str(e)
    if sem:
        floor = max(SEM_MIN, sem[0][1] - SEM_WINDOW)
        sem = [(cid, s) for cid, s in sem if s >= floor]

    kw: list[int] = []
    fq = fts_query(phrases, terms)
    if fq:
        # Rank in the index first and read only the best passages: a common word is in tens of
        # thousands of them in a large library, and reading them all took seconds.
        params = [fq]
        within = ""
        if article_id is not None:
            within = "AND rowid IN (SELECT id FROM chunks WHERE article_id = ?)"
            params.append(article_id)
        params.append(k * 3)
        sql = f"""SELECT c.id, c.text FROM (
                      SELECT rowid AS chunk_id, bm25(chunks_fts) AS score FROM chunks_fts
                      WHERE chunks_fts MATCH ? {within} ORDER BY score LIMIT ?) best
                  JOIN chunks c ON c.id = best.chunk_id ORDER BY best.score"""
        patterns = item_patterns(phrases, terms)
        try:
            kw = [r[0] for r in conn.execute(sql, params) if keyword_match(r[1], phrases, patterns)][:k]
        except sqlite3.OperationalError:
            kw = []

    scores: dict[int, dict] = {}
    for rank, (cid, sim) in enumerate(sem):
        scores.setdefault(cid, {"rrf": 0.0, "sim": None, "kw_rank": None})
        scores[cid]["rrf"] += 1.0 / (RRF_K + rank + 1)
        scores[cid]["sim"] = sim
    for rank, cid in enumerate(kw):
        scores.setdefault(cid, {"rrf": 0.0, "sim": None, "kw_rank": None})
        scores[cid]["rrf"] += 1.0 / (RRF_K + rank + 1)
        scores[cid]["kw_rank"] = rank
    if not scores:
        return [], sem_error

    ids = list(scores)
    rows = conn.execute(
        f"""SELECT c.id, c.article_id, c.kind, c.section, c.section_id, c.page_start, c.page_end, c.label,
                   c.text, c.annotation_id
            FROM chunks c WHERE c.id IN ({",".join("?" * len(ids))})""",
        ids,
    ).fetchall()
    hits = []
    for r in rows:
        h = dict(r)
        h.update(scores[r["id"]])
        h["keyword"] = h["kw_rank"] is not None
        hits.append(h)
    hits.sort(key=lambda h: h["rrf"], reverse=True)
    return hits, sem_error


def _articles(conn: sqlite3.Connection, ids) -> dict[int, dict]:
    ids = list(ids)
    if not ids:
        return {}
    rows = conn.execute(
        f"""SELECT id, title, authors, year, journal, doi, tags, page_count, status, duplicate_of
            FROM articles WHERE id IN ({",".join("?" * len(ids))})""",
        ids,
    ).fetchall()
    return {r["id"]: db.article_dict(r) for r in rows}


def search_articles(conn: sqlite3.Connection, query: str, limit: int = 30, snippets: int = 3) -> dict:
    """Search results grouped per article, for the web UI."""
    hits, sem_error = hybrid(conn, query)
    phrases, terms = parse_query(query)
    kw_re = keyword_regex(phrases, terms)
    groups: dict[int, list[dict]] = {}
    for h in hits:
        groups.setdefault(h["article_id"], []).append(h)

    def group_score(hs):
        return sum(w * h["rrf"] for w, h in zip((1.0, 0.5, 0.25), hs))

    ranked = sorted(groups.items(), key=lambda kv: group_score(kv[1]), reverse=True)[:limit]
    arts = _articles(conn, [aid for aid, _ in ranked])
    top = group_score(ranked[0][1]) if ranked else 1.0
    results = []
    for aid, hs in ranked:
        results.append({
            "article": arts.get(aid),
            "score": round(group_score(hs) / top, 3),
            "best_similarity": round(max((h["sim"] or 0) for h in hs), 3),
            "counts": {
                "keyword": sum(1 for h in hs if h["keyword"] and h["kind"] in ("text", "caption")),
                "semantic": sum(1 for h in hs if h["sim"] is not None and h["kind"] in ("text", "caption")),
                "notes": sum(1 for h in hs if h["kind"] in ("annotation", "note")),
            },
            "matches": [
                {
                    "chunk_id": h["id"], "kind": h["kind"], "section": h["section"], "page": h["page_start"],
                    "label": h["label"], "keyword": h["keyword"], "similarity": h["sim"] and round(h["sim"], 3),
                    "annotation_id": h["annotation_id"],
                    "snippet": make_snippet(h["text"], kw_re, terms),
                }
                for h in hs[:snippets]
            ],
        })
    return {"query": query, "terms": phrases + terms, "results": results, "semantic_error": sem_error}


def search_passages(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 8,
    article_id: int | None = None,
    include_notes: bool = True,
    per_article: int = 4,
) -> tuple[list[dict], str | None]:
    """Best passages for a query (used by the MCP server), with article metadata attached."""
    hits, sem_error = hybrid(conn, query, article_id=article_id)
    if not include_notes:
        hits = [h for h in hits if h["kind"] in ("text", "caption")]
    if article_id is None:
        # Don't cite the same text twice: skip article text of copies flagged as duplicates
        # (their original is in the library); the user's own notes on them still count.
        dupes = {r[0] for r in conn.execute("SELECT id FROM articles WHERE duplicate_of IS NOT NULL")}
        hits = [h for h in hits if h["article_id"] not in dupes or h["kind"] in ("annotation", "note")]
    chosen, per = [], {}
    for h in hits:
        if article_id is None and per.get(h["article_id"], 0) >= per_article:
            continue
        per[h["article_id"]] = per.get(h["article_id"], 0) + 1
        chosen.append(h)
        if len(chosen) >= limit:
            break
    arts = _articles(conn, {h["article_id"] for h in chosen})
    for h in chosen:
        h["article"] = arts.get(h["article_id"])
    return chosen, sem_error


def similar_passages(
    conn: sqlite3.Connection,
    chunk_id: int,
    limit: int = 8,
    focus: str | None = None,
    other_articles_only: bool = True,
    per_article: int = 3,
) -> tuple[dict | None, list[dict], list[dict], str | None]:
    """Passages closest in meaning to a stored passage, optionally steered towards one idea
    of it with a `focus` phrase. Returns (source passage, hits, verbatim, error), where
    `verbatim` lists near-identical passages in other articles (other versions, reused text)
    that are kept out of the hits so they don't crowd out genuinely related passages."""
    src = conn.execute(
        "SELECT id, article_id, kind, section, page_start, page_end, label, text, annotation_id FROM chunks WHERE id = ?",
        (chunk_id,),
    ).fetchone()
    if src is None:
        return None, [], [], f"No passage with ID {chunk_id}."
    src = dict(src)
    src["article"] = _articles(conn, [src["article_id"]]).get(src["article_id"])
    row = conn.execute("SELECT embedding FROM chunks_vec WHERE chunk_id = ?", (chunk_id,)).fetchone()
    if row is None:
        return src, [], [], "This passage has no embedding yet (Ollama was unavailable when it was indexed)."
    vec = np.frombuffer(row[0], dtype=np.float32)
    if focus and focus.strip():
        try:
            vec = vec + embed_query(focus)  # equal blend of the passage and the idea asked about
        except EmbeddingError as e:
            return src, [], [], str(e)
        vec = vec / np.linalg.norm(vec)
    raw = np.frombuffer(row[0], dtype=np.float32)  # verbatim check uses the passage itself, not the focus

    # Copies of the source article (flagged duplicates either way) would match trivially.
    copies = {r[0] for r in conn.execute(
        "SELECT duplicate_of FROM articles WHERE id = ? AND duplicate_of IS NOT NULL", (src["article_id"],))}
    copies |= {r[0] for r in conn.execute("SELECT id FROM articles WHERE duplicate_of = ?", (src["article_id"],))}
    dupes = {r[0] for r in conn.execute("SELECT id FROM articles WHERE duplicate_of IS NOT NULL")}
    candidates = conn.execute(
        """SELECT v.chunk_id, v.distance, c.article_id, c.kind, v.embedding FROM chunks_vec v
           JOIN chunks c ON c.id = v.chunk_id WHERE v.embedding MATCH ? AND v.k = 400 ORDER BY v.distance""",
        (db.serialize(vec),),
    ).fetchall()
    # An unflagged article that contains this very passage (e.g. a preprint the user chose to keep
    # next to the published version) is another version of the same text: name it once, and leave
    # all its passages out, as they relate to the source the way same-article passages do.
    verbatim: list[tuple[int, int, float]] = []
    for cid, _, aid, kind, emb in candidates:
        if aid == src["article_id"] or aid in copies or kind not in ("text", "caption"):
            continue
        same_text = float(np.frombuffer(emb, dtype=np.float32) @ raw)
        if same_text >= VERBATIM and aid not in {v[0] for v in verbatim}:
            verbatim.append((aid, cid, same_text))
    versions = copies | {aid for aid, _, _ in verbatim}

    chosen: list[tuple[int, float]] = []
    per: dict[int, int] = {}
    for cid, dist, aid, kind, _ in candidates:
        sim = 1.0 - dist
        if sim < SIMILAR_MIN or len(chosen) >= limit:
            break
        if cid == chunk_id or aid in versions or (other_articles_only and aid == src["article_id"]):
            continue
        if aid in dupes and kind in ("text", "caption"):
            continue
        if per.get(aid, 0) >= per_article:
            continue
        per[aid] = per.get(aid, 0) + 1
        chosen.append((cid, sim))
    arts = _articles(conn, {aid for aid, _, _ in verbatim})
    verbatim_out = [{"article_id": aid, "chunk_id": cid, "sim": s, "article": arts.get(aid)} for aid, cid, s in verbatim]
    if not chosen:
        return src, [], verbatim_out, None
    rows = {
        r["id"]: dict(r) for r in conn.execute(
            f"""SELECT id, article_id, kind, section, section_id, page_start, page_end, label, text, annotation_id
                FROM chunks WHERE id IN ({",".join("?" * len(chosen))})""",
            [cid for cid, _ in chosen],
        )
    }
    arts = _articles(conn, {r["article_id"] for r in rows.values()})
    hits = []
    for cid, sim in chosen:
        h = rows[cid]
        h.update(sim=sim, keyword=False, article=arts.get(h["article_id"]))
        hits.append(h)
    return src, hits, verbatim_out, None


def _pdf_rect(r: pymupdf.Rect, to_pdf: pymupdf.Matrix, pno: int) -> list:
    pr = r * to_pdf
    return [pno, round(pr.x0, 1), round(pr.y0, 1), round(pr.x1, 1), round(pr.y1, 1)]


def _keyword_rects(page: pymupdf.Page, pno: int, phrases: list[str], terms: list[str]) -> tuple[list[list], list[int]]:
    """Words on the page that start with a query term's stem, plus exact phrase occurrences.
    Also returns each rect's position in reading order (its word index on the page)."""
    to_pdf = ~page.transformation_matrix
    words = page.get_text("words")
    norm = [re.sub(r"^\W+|\W+$", "", w[4]).lower() for w in words]
    stems = [stem(t) for t in terms]
    hits: dict[int, list] = {}
    for i, w in enumerate(norm):
        parts = [w, *w.split("-")] if "-" in w else [w]
        if any(p.startswith(s) for s in stems for p in parts):
            hits[i] = _pdf_rect(pymupdf.Rect(words[i][:4]), to_pdf, pno)
    for phrase in phrases:
        tokens = [re.sub(r"^\W+|\W+$", "", t).lower() for t in phrase.split()]
        n = len(tokens)
        for i in range(len(norm) - n + 1):
            if norm[i : i + n] == tokens:
                for j in range(i, i + n):
                    hits[j] = _pdf_rect(pymupdf.Rect(words[j][:4]), to_pdf, pno)
    order = sorted(hits)
    return [hits[i] for i in order], order


def _reading_order(doc: pymupdf.Document, cache: dict, rect: list) -> int:
    """Position in reading order of the word at the start of a [page, x0, y0, x1, y1] rect."""
    pno = rect[0]
    if pno not in cache:
        page = doc[pno]
        to_pdf = ~page.transformation_matrix
        cache[pno] = [pymupdf.Rect(w[:4]) * to_pdf for w in page.get_text("words")]
    target = pymupdf.Rect(rect[1:]) + (-1, -1, 1, 1)
    words = cache[pno]
    for i, w in enumerate(words):
        if target.contains(pymupdf.Point((w.x0 + w.x1) / 2, (w.y0 + w.y1) / 2)):
            return i
    centre = pymupdf.Point(rect[1], (rect[2] + rect[4]) / 2)
    return min(range(len(words)), key=lambda i: abs(words[i].tl - centre), default=0)


def article_highlights(conn: db.Connection, article_id: int, query: str = "", focus_chunk: int | None = None) -> dict:
    """Rectangles to paint on the PDF: keyword hits (yellow), best semantic sentences (blue)
    and optionally one cited passage."""
    art = conn.execute("SELECT sha256 FROM articles WHERE id = ?", (article_id,)).fetchone()
    out: dict = {"keyword": [], "semantic": [], "annotations": [], "focus": None, "terms": [], "error": None}
    if art is None:
        return out
    query = (query or "").strip()
    if query:
        phrases, terms = parse_query(query)
        needles = phrases + terms
        out["terms"] = needles
        with pymupdf.open(pdf_path(conn, art["sha256"])) as doc:
            for pno, page in enumerate(doc):
                if not needles:
                    break
                rects, order = _keyword_rects(page, pno, phrases, terms)
                if rects:
                    out["keyword"].append({"page": pno, "count": len(rects), "rects": rects, "order": order})
            try:
                if not is_exact_query(query):
                    out["semantic"], out["annotations"] = _semantic_highlights(conn, article_id, query)
            except EmbeddingError as e:
                out["error"] = str(e)
            words: dict = {}
            for s in out["semantic"]:  # lets the viewer step through all matches in reading order
                s["order"] = _reading_order(doc, words, s["rects"][0]) if s["rects"] else 0
    if focus_chunk:
        row = conn.execute(
            "SELECT id, kind, section, page_start, label, text, positions FROM chunks WHERE id = ? AND article_id = ?",
            (focus_chunk, article_id),
        ).fetchone()
        if row:
            positions = json.loads(row["positions"]) if row["positions"] else []
            out["focus"] = {
                "chunk_id": row["id"], "kind": row["kind"], "section": row["section"], "page": row["page_start"],
                "label": row["label"], "text": row["text"],
                "rects": spans_to_rects(positions, 0, len(row["text"])) if positions else [],
            }
    return out


def _semantic_highlights(conn: sqlite3.Connection, article_id: int, query: str) -> tuple[list[dict], list[int]]:
    qv = embed_query(query)
    rows = conn.execute(
        """SELECT v.chunk_id, v.distance, c.kind, c.section, c.page_start, c.label, c.text, c.positions,
                  c.annotation_id
           FROM chunks_vec v JOIN chunks c ON c.id = v.chunk_id
           WHERE v.embedding MATCH ? AND v.k = 12 AND v.article_id = ?
           ORDER BY v.distance""",
        (db.serialize(qv), article_id),
    ).fetchall()
    if not rows:
        return [], []
    best = 1.0 - rows[0]["distance"]
    floor = max(SEM_MIN, best - 0.08)
    matched_annotations = [r["annotation_id"] for r in rows if r["annotation_id"] and 1 - r["distance"] >= floor]
    passages = [r for r in rows if r["positions"] and 1 - r["distance"] >= floor][:5]
    results = []
    for r in passages:
        text = r["text"]
        cached = sentence_cache.get(text)
        if cached is None:
            spans = split_sentences(text)
            vecs = embed([text[s:e] for s, e in spans])
            cached = (spans, vecs)
            sentence_cache.put(text, cached)
        spans, vecs = cached
        sims = vecs @ qv
        order = np.argsort(-sims)
        top = float(sims[order[0]])
        picked = sorted(int(i) for i in order[:3] if sims[i] >= top - 0.05)
        positions = json.loads(r["positions"])
        rects = [rect for i in picked for rect in spans_to_rects(positions, *spans[i])]
        results.append({
            "chunk_id": r["chunk_id"], "kind": r["kind"], "section": r["section"], "page": r["page_start"],
            "label": r["label"], "similarity": round(1 - r["distance"], 3),
            "sentences": [text[spans[i][0] : spans[i][1]] for i in picked],
            "rects": rects,
        })
    return results, matched_annotations
