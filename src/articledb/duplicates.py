"""Detecting articles that are already in the library under a different file
(another download, preprint vs. published version, an annotated copy, ...).

Byte-identical files are refused at upload time (same SHA-256). Everything else is
checked after processing: same DOI, same arXiv ID, same title, or largely the same
text (MinHash estimate of the overlap in 5-word phrases). A match flags the newer
article as a possible duplicate of the older one; the user decides what to keep.
"""

import hashlib
import json
import re
import sqlite3

import numpy as np

NUM_PERM = 128
SHINGLE = 5
MERSENNE31 = (1 << 31) - 1
SIMILAR_TEXT = 0.35  # estimated share of identical 5-word phrases

_rng = np.random.default_rng(20261031)
_A = _rng.integers(1, MERSENNE31, NUM_PERM, dtype=np.uint64)
_B = _rng.integers(0, MERSENNE31, NUM_PERM, dtype=np.uint64)


def minhash(text: str) -> bytes | None:
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < 50:
        return None
    shingles = {" ".join(words[i : i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}
    hashes = np.fromiter(
        (int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "little") % MERSENNE31 for s in shingles),
        dtype=np.uint64,
        count=len(shingles),
    )
    signature = ((np.outer(_A, hashes) + _B[:, None]) % MERSENNE31).min(axis=1)
    return signature.astype(np.uint32).tobytes()


def text_similarity(a: bytes | None, b: bytes | None) -> float:
    if not a or not b:
        return 0.0
    return float(np.mean(np.frombuffer(a, dtype=np.uint32) == np.frombuffer(b, dtype=np.uint32)))


def update_fingerprint(conn: sqlite3.Connection, article_id: int) -> None:
    text = " ".join(
        r[0] for r in conn.execute(
            "SELECT text FROM chunks WHERE article_id = ? AND kind = 'text' ORDER BY seq", (article_id,)
        )
    )
    conn.execute("UPDATE articles SET minhash = ? WHERE id = ?", (minhash(text), article_id))
    conn.commit()


def _norm_title(title: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _surname(authors_json: str | None) -> str:
    authors = json.loads(authors_json or "[]")
    return authors[0].split()[-1].lower() if authors and authors[0].split() else ""


def find_duplicate(conn: sqlite3.Connection, article_id: int) -> tuple[int, str] | None:
    """The oldest article this one duplicates, with a human-readable reason."""
    art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None:
        return None
    ignore = set(json.loads(art["duplicate_ignore"] or "[]"))
    title = _norm_title(art["title"])
    others = conn.execute(
        """SELECT id, title, authors, year, doi, arxiv_id, canonical_url, minhash, duplicate_ignore FROM articles
           WHERE id < ? AND status = 'ready' ORDER BY id""",
        (article_id,),
    ).fetchall()
    for o in others:
        if o["id"] in ignore or article_id in json.loads(o["duplicate_ignore"] or "[]"):
            continue
        reasons = []
        if art["doi"] and o["doi"] and art["doi"].lower() == o["doi"].lower():
            reasons.append(f"same DOI ({art['doi']})")
        if art["arxiv_id"] and o["arxiv_id"] and art["arxiv_id"] == o["arxiv_id"]:
            reasons.append(f"same arXiv ID ({art['arxiv_id']})")
        if art["canonical_url"] and art["canonical_url"] == o["canonical_url"]:
            reasons.append("same web address")
        if len(title) >= 20 and title == _norm_title(o["title"]):
            a, b = _surname(art["authors"]), _surname(o["authors"])
            if not a or not b or a == b or (art["year"] and art["year"] == o["year"]):
                reasons.append("same title")
        sim = text_similarity(art["minhash"], o["minhash"])
        if sim >= SIMILAR_TEXT:
            reasons.append(f"{round(sim * 100)}% identical text")
        elif reasons and sim > 0:
            reasons.append(f"only {round(sim * 100)}% identical text — maybe a different version")
        if reasons:
            return o["id"], ", ".join(reasons)
    return None


def check_duplicate(conn: sqlite3.Connection, article_id: int) -> tuple[int, str] | None:
    """Re-evaluate and store the duplicate flag of one article."""
    found = find_duplicate(conn, article_id)
    conn.execute(
        "UPDATE articles SET duplicate_of = ?, duplicate_reason = ? WHERE id = ?",
        (found[0] if found else None, found[1] if found else None, article_id),
    )
    conn.commit()
    return found


def keep_both(conn: sqlite3.Connection, article_id: int) -> None:
    """User says this is not a duplicate: clear the flag and never flag this pair again."""
    art = conn.execute("SELECT duplicate_of, duplicate_ignore FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None or art["duplicate_of"] is None:
        return
    ignore = sorted(set(json.loads(art["duplicate_ignore"] or "[]")) | {art["duplicate_of"]})
    conn.execute("UPDATE articles SET duplicate_ignore = ? WHERE id = ?", (json.dumps(ignore), article_id))
    conn.commit()
    check_duplicate(conn, article_id)  # it may still duplicate yet another article


def recheck_after_edit(conn: sqlite3.Connection, article_id: int) -> None:
    """Title/DOI/authors/year edits can create or remove matches with this article."""
    art = conn.execute("SELECT title, doi FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None:
        return
    ids = {article_id}
    ids |= {r[0] for r in conn.execute("SELECT id FROM articles WHERE duplicate_of = ?", (article_id,))}
    ids |= {
        r[0] for r in conn.execute(
            "SELECT id FROM articles WHERE id > ? AND ((doi IS NOT NULL AND lower(doi) = lower(?)) OR lower(title) = lower(?))",
            (article_id, art["doi"], art["title"]),
        )
    }
    for i in sorted(ids):
        check_duplicate(conn, i)


def backfill(conn: sqlite3.Connection) -> int:
    """Fingerprint and check articles indexed before duplicate detection existed."""
    ids = [r[0] for r in conn.execute("SELECT id FROM articles WHERE status = 'ready' AND minhash IS NULL ORDER BY id")]
    for article_id in ids:
        update_fingerprint(conn, article_id)
    for article_id in ids:
        check_duplicate(conn, article_id)
    return len(ids)
