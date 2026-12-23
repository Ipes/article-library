import pymupdf
import pytest

from articledb import config, db, duplicates, ingest, libraries, search
from articledb.pdfparse import parse_pdf, spans_to_rects, split_sentences


def make_pdf(path, extra=""):
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72

    def write(text, size=10, bold=False, gap=14):
        nonlocal y
        page.insert_text((72, y), text, fontsize=size, fontname="hebo" if bold else "helv")
        y += gap

    write("Sourdough Fermentation Dynamics", size=18, bold=True, gap=30)
    write("Abstract", size=12, bold=True, gap=18)
    write("We study how wild yeast and lactic acid bacteria interact during sourdough fermentation.")
    write("Longer fermentation increases acidity and improves bread flavour.", gap=24)
    write("1 Introduction", size=12, bold=True, gap=18)
    write("Bread making is an ancient craft. Starter cultures differ between bakeries, e.g. in")
    write("their dominant species. The temperature of the dough strongly affects the rise.", gap=24)
    write("2 Methods", size=12, bold=True, gap=18)
    write("Dough samples were incubated at 20, 25 and 30 degrees for twelve hours each.", gap=24)
    if extra:
        write(extra, gap=24)
    write("Figure 1: Acidity of the dough over time at three temperatures.", size=9, gap=24)
    write("References", size=12, bold=True, gap=18)
    write("[1] A. Baker. Bread science. Journal of Crumb, 2001.")
    doc.save(path)
    return path


def test_parse_query_and_exact_queries():
    phrases, terms = search.parse_query('what is the "rise time" of dough at higher temperature')
    assert phrases == ["rise time"]
    assert terms == ["dough", "higher", "temperature"]
    assert search.is_exact_query('"rise time"')
    assert not search.is_exact_query('"rise time" dough')


def test_keyword_match_requires_coverage():
    phrases, terms = search.parse_query("deeper networks higher training error")
    pats = search.item_patterns(phrases, terms)
    assert search.keyword_match("The deeper network has higher training error.", phrases, pats)
    assert not search.keyword_match("Training took two days.", phrases, pats)


def test_split_sentences_keeps_abbreviations():
    text = "Results differ, e.g. in yeast. See Fig. 2 for the full set of details. Smith et al. agree with this finding here."
    spans = [text[s:e] for s, e in split_sentences(text)]
    assert spans == ["Results differ, e.g. in yeast.", "See Fig. 2 for the full set of details.", "Smith et al. agree with this finding here."]


def test_spans_to_rects_partial_lines():
    positions = [[0, 100, 700, 200, 710, 0, 10], [0, 100, 688, 200, 698, 11, 21]]
    rects = spans_to_rects(positions, 5, 16)
    assert rects == [[0, 150.0, 700, 200.0, 710], [0, 100.0, 688, 150.0, 698]]


def test_parse_pdf_sections_and_captions(tmp_path):
    parsed = parse_pdf(str(make_pdf(tmp_path / "paper.pdf")))
    assert parsed.title == "Sourdough Fermentation Dynamics"
    titles = [(s.title, s.kind) for s in parsed.sections]
    assert ("Abstract", "body") in titles
    assert ("1 Introduction", "body") in titles
    assert ("2 Methods", "body") in titles
    assert ("References", "references") in titles
    captions = [c for c in parsed.chunks if c.kind == "caption"]
    assert [c.label for c in captions] == ["Figure 1"]
    assert all("Baker" not in c.text for c in parsed.chunks)  # reference list is not indexed
    assert parsed.abstract.startswith("We study how wild yeast")
    # every line position must point at the page area where that text is printed
    doc = pymupdf.open(tmp_path / "paper.pdf")
    page = doc[0]
    for chunk in parsed.chunks:
        for pno, x0, y0, x1, y1, s, e in chunk.positions:
            words = chunk.text[s:e].split()
            rect = pymupdf.Rect(x0, y0, x1, y1) * page.transformation_matrix
            mid = (rect.y0 + rect.y1) / 2
            assert page.get_textbox(pymupdf.Rect(rect.x0, mid - 1, rect.x1, mid + 1)).split()[:2] == words[:2]


def test_ingest_search_and_annotations(library, tmp_path):
    conn = library
    data = make_pdf(tmp_path / "paper.pdf").read_bytes()
    article_id, new = ingest.store_pdf(conn, data, "paper.pdf")
    assert new and ingest.store_pdf(conn, data, "copy.pdf") == (article_id, False)
    ingest.ingest_article(conn, article_id)
    art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    assert art["status"] == "ready" and art["title"] == "Sourdough Fermentation Dynamics"

    hits, err = search.search_passages(conn, "dough temperature incubated")
    assert err is None and hits[0]["section"] == "2 Methods" and hits[0]["keyword"]

    conn.execute(
        "INSERT INTO annotations(article_id, page, rects, quote, note) VALUES (?, 0, '[[0, 72, 600, 300, 610]]', ?, ?)",
        (article_id, "Longer fermentation increases acidity", "Compare with the rye starter study"),
    )
    conn.commit()
    ann_id = conn.execute("SELECT max(id) FROM annotations").fetchone()[0]
    ingest.index_annotation(conn, ann_id)
    hits, _ = search.search_passages(conn, "rye starter")
    assert hits[0]["kind"] == "annotation" and hits[0]["annotation_id"] == ann_id

    conn.execute("UPDATE articles SET notes = ? WHERE id = ?", ("Great background for my baking chapter.", article_id))
    conn.commit()
    ingest.index_notes(conn, article_id)
    hits, _ = search.search_passages(conn, "baking chapter")
    assert hits[0]["kind"] == "note"

    hl = search.article_highlights(conn, article_id, "acidity temperature")
    assert hl["keyword"] and hl["semantic"] and hl["semantic"][0]["rects"]
    kw = hl["keyword"][0]
    assert len(kw["order"]) == len(kw["rects"]) and kw["order"] == sorted(kw["order"])
    assert all(isinstance(s["order"], int) for s in hl["semantic"])

    ingest.delete_article(conn, article_id)
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0] == 0


def make_other_pdf(path):
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        "Coral Reef Recovery After Marine Heatwaves",
        "Abstract",
        "We monitored twelve coral reefs in the Pacific for five years after a severe heatwave.",
        "Reefs with diverse fish communities recovered faster than reefs dominated by algae.",
        "1 Introduction",
        "Marine heatwaves are becoming more frequent as ocean temperatures rise worldwide and",
        "coral bleaching events now threaten reef ecosystems that support many coastal communities.",
    ]
    for i, text in enumerate(lines):
        page.insert_text((72, 72 + 20 * i), text, fontsize=18 if i == 0 else 10, fontname="hebo" if i in (0, 1, 4) else "helv")
    doc.save(path)
    return path


def test_duplicates_are_flagged_and_resolvable(library, tmp_path):
    conn = library

    def add(path):
        article_id, new = ingest.store_pdf(conn, path.read_bytes(), path.name)
        assert new
        ingest.ingest_article(conn, article_id)
        return article_id

    def flag(article_id):
        return conn.execute("SELECT duplicate_of FROM articles WHERE id = ?", (article_id,)).fetchone()[0]

    a = add(make_pdf(tmp_path / "a.pdf"))
    b = add(make_pdf(tmp_path / "b.pdf", extra="This revised version adds a short paragraph about rye flour."))
    c = add(make_other_pdf(tmp_path / "c.pdf"))
    assert flag(a) is None and flag(b) == a and flag(c) is None
    reason = conn.execute("SELECT duplicate_reason FROM articles WHERE id = ?", (b,)).fetchone()[0]
    assert "same title" in reason and "identical text" in reason

    # the copy's text is not cited twice to Claude
    hits, _ = search.search_passages(conn, "dough samples incubated degrees")
    assert {h["article_id"] for h in hits} == {a}

    # "keep both" clears the flag for good
    duplicates.keep_both(conn, b)
    assert flag(b) is None and duplicates.check_duplicate(conn, b) is None

    # deleting an original re-evaluates its copies
    d = add(make_pdf(tmp_path / "d.pdf", extra="Yet another download of the very same sourdough paper."))
    assert flag(d) == a
    ingest.delete_article(conn, a)
    assert flag(d) == b  # still a copy of b, which the user kept


def test_existing_database_is_migrated(tmp_path):
    conn = db.connect(tmp_path)
    conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, title TEXT, "
                 "status TEXT NOT NULL DEFAULT 'queued', notes TEXT DEFAULT '')")
    conn.execute("INSERT INTO articles(sha256, title, status) VALUES ('x', 'Old article', 'ready')")
    conn.commit()
    db.init_db(tmp_path)
    db.init_db(tmp_path)  # idempotent
    columns = {r[1] for r in conn.execute("PRAGMA table_info(articles)")}
    assert {"minhash", "duplicate_of", "duplicate_reason", "duplicate_ignore"} <= columns
    assert conn.execute("SELECT title FROM articles").fetchone()[0] == "Old article"
    conn.close()


def test_single_folders_become_folder_links(tmp_path):
    """Libraries from when an article had one folder (articles.folder_id) keep their filing."""
    db.init_db(tmp_path)
    conn = db.connect(tmp_path)
    conn.execute("ALTER TABLE articles ADD COLUMN folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL")
    conn.execute("INSERT INTO folders(id, name) VALUES (7, 'Thesis')")
    conn.execute("INSERT INTO articles(id, sha256, title, folder_id) VALUES (1, 'a', 'Filed', 7), (2, 'b', 'Unfiled', NULL)")
    conn.commit()
    db.init_db(tmp_path)
    db.init_db(tmp_path)  # idempotent
    assert [tuple(r) for r in conn.execute("SELECT article_id, folder_id FROM article_folders")] == [(1, 7)]
    assert conn.execute("SELECT COUNT(*) FROM articles WHERE folder_id IS NOT NULL").fetchone()[0] == 0
    assert "folder_id" not in db.article_dict(conn.execute("SELECT * FROM articles WHERE id = 1").fetchone())
    conn.close()


def test_similar_passages(library, tmp_path):
    conn = library
    ids = []
    for path in (make_pdf(tmp_path / "a.pdf"), make_other_pdf(tmp_path / "c.pdf"),
                 make_pdf(tmp_path / "b.pdf", extra="A second download of the same sourdough paper.")):
        article_id, _ = ingest.store_pdf(conn, path.read_bytes(), path.name)
        ingest.ingest_article(conn, article_id)
        ids.append(article_id)
    a, c, b = ids
    assert conn.execute("SELECT duplicate_of FROM articles WHERE id = ?", (b,)).fetchone()[0] == a
    source = conn.execute(
        "SELECT id FROM chunks WHERE article_id = ? AND kind = 'text' AND text LIKE '%ancient craft%'", (a,)
    ).fetchone()[0]

    src, hits, verbatim, err = search.similar_passages(conn, source)
    assert err is None and src["id"] == source and verbatim == []  # flagged copy b is skipped entirely
    assert hits and {h["article_id"] for h in hits} == {c}  # not itself, its article, or its copy b
    assert all(h["sim"] is not None and h["article"]["id"] == c for h in hits)

    _, hits, _, _ = search.similar_passages(conn, source, other_articles_only=False, focus="bread temperature")
    found = {h["article_id"] for h in hits}
    assert a in found and b not in found and source not in {h["id"] for h in hits}

    # once the user keeps both copies, b's identical passage is reported separately, not as a hit
    duplicates.keep_both(conn, b)
    _, hits, verbatim, _ = search.similar_passages(conn, source)
    assert [v["article_id"] for v in verbatim] == [b]
    assert {h["article_id"] for h in hits} == {c}  # none of the other version's passages

    assert search.similar_passages(conn, 999999)[0] is None


def test_citation_names_and_local_styles():
    from articledb import citations

    assert citations.split_name("Aidan N. Gomez") == ("Aidan N.", "Gomez")
    assert citations.split_name("Ludwig van Beethoven") == ("Ludwig", "van Beethoven")
    assert citations.split_name("Kaiser, Lukasz") == ("Lukasz", "Kaiser")
    assert citations.initials("Wen-tau") == "W.-T." and citations.initials("Aidan N.", dots=False) == "AN"

    preprint = {"title": "Attention Is All You Need", "authors": ["Ashish Vaswani", "Noam Shazeer"],
                "year": 2017, "journal": "arXiv", "doi": None, "arxiv_id": "1706.03762"}
    assert citations.format_local(preprint, "apa") == (
        "Vaswani, A. & Shazeer, N. (2017). Attention Is All You Need (arXiv:1706.03762). arXiv. "
        "https://doi.org/10.48550/arXiv.1706.03762")
    assert citations.format_local(preprint, "acs").startswith("Vaswani, A.; Shazeer, N. Attention Is All You Need. arXiv 2017, arXiv:1706.03762.")
    bib = citations.format_local(preprint, "bibtex")
    assert bib.startswith("@misc{vaswani2017attention,") and "eprint = {1706.03762}" in bib

    journal = {"title": "Sourdough Fermentation Dynamics", "authors": [], "year": None,
               "journal": "Journal of Crumb", "doi": None, "arxiv_id": None}
    for style in citations.STYLES:  # every style copes with missing authors, year and DOI
        text = citations.format_local(journal, style)
        assert "Sourdough Fermentation Dynamics" in text and "None" not in text


def test_download_file_names():
    from articledb import citations

    art = {"title": "Attention Is All You Need", "authors": ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar"],
           "year": 2017}
    assert citations.file_name(art) == "Vaswani et al. - 2017 - Attention Is All You Need.pdf"
    assert citations.file_name({**art, "authors": art["authors"][:2]}) == (
        "Vaswani and Shazeer - 2017 - Attention Is All You Need.pdf")
    assert citations.file_name({"title": "Bread: A/B tests?\nOf \"crumb\"", "authors": ["Ludwig van Beethoven"],
                                "year": None}) == "van Beethoven - Bread - A-B tests Of crumb.pdf"
    assert citations.file_name({"title": "word " * 40, "authors": [], "year": 2001}) == (
        "2001 - " + "word " * 19 + "word.pdf")
    assert citations.file_name({"title": "", "authors": [], "year": None}) == "article.pdf"


def test_citation_cleanup_of_doi_org_output():
    from articledb import citations

    assert citations.clean_online("(1)Andrews, B. I. Title. J. Org. Chem. 2020, 86 (1), 49–61.", "acs") == \
        "Andrews, B. I. Title. J. Org. Chem. 2020, 86 (1), 49–61."
    assert citations.clean_online("Andrews (2020) “T,” The Journal. Edited by , 86(1), pp. 49–61.", "harvard") == \
        "Andrews (2020) “T,” The Journal, 86(1), pp. 49–61."
    assert citations.clean_online("Kaiser, L., &amp; Polosukhin, I. (2017). <i>Attention</i>.", "apa") == \
        "Kaiser, L., & Polosukhin, I. (2017). Attention."
    bib = citations.clean_online(" @article{Andrews_2020, title={A, B and {C}}, volume={86}, year={2020} }", "bibtex",
                                 {"title": "A study", "authors": ["Benjamin Andrews"], "year": 2020})
    assert bib == "@article{andrews2020study,\n  title = {A, B and {C}},\n  volume = {86},\n  year = {2020}\n}"


def test_citations_use_doi_org_and_cache(library, monkeypatch):
    from articledb import citations

    conn = library
    conn.execute("INSERT INTO articles(sha256, title, authors, year, doi, status) VALUES "
                 "('s1', 'A Paper', '[\"Ann Smith\"]', 2021, '10.1000/xyz', 'ready')")
    conn.commit()
    article_id = conn.execute("SELECT id FROM articles WHERE sha256 = 's1'").fetchone()[0]

    # offline (the fixture disables online lookups): built locally
    assert citations.get_citation(conn, article_id, "apa")["source"] == "local"

    calls = []
    monkeypatch.setattr(config, "ONLINE_METADATA", True)
    monkeypatch.setattr(citations, "fetch_online", lambda doi, style, art: calls.append(style) or f"[{style} {doi}]")
    assert citations.get_citation(conn, article_id, "acs") == {"style": "acs", "text": "[acs 10.1000/xyz]", "source": "doi"}
    citations.get_citation(conn, article_id, "acs")
    assert calls == ["acs"]  # second request served from the cache
    citations.forget(conn, article_id)
    citations.get_citation(conn, article_id, "acs")
    assert calls == ["acs", "acs"]
    with pytest.raises(ValueError):
        citations.get_citation(conn, article_id, "mla")


def test_bibtex_key_follows_published_year():
    from articledb import citations

    bib = citations.pretty_bibtex("@inproceedings{He_2016, title={Deep Residual Learning}, year={2016}}",
                                  {"title": "Deep Residual Learning", "authors": ["Kaiming He"], "year": 2015})
    assert bib.startswith("@inproceedings{he2016deep,")


def _add(conn, path):
    article_id, new = ingest.store_pdf(conn, path.read_bytes(), path.name)
    assert new
    ingest.ingest_article(conn, article_id)
    return article_id


def test_libraries_are_isolated(data_dir, fake_ai, tmp_path):
    anna, bob = libraries.library_dir("anna"), libraries.library_dir("bob")
    for lib in (anna, bob):
        db.init_db(lib)
    a, b = db.connect(anna), db.connect(bob)
    try:
        assert _add(a, make_pdf(tmp_path / "sourdough.pdf")) == 1
        assert _add(b, make_other_pdf(tmp_path / "other.pdf")) == 1  # same ids, different articles
        hits, _ = search.search_passages(b, "sourdough fermentation acidity")
        assert all("Sourdough" not in h["article"]["title"] for h in hits)
        assert ingest.pdf_path(a, a.execute("SELECT sha256 FROM articles").fetchone()[0]).parent == anna / "pdfs"

        # Highlights are computed per library, even though chunk ids overlap between them.
        search.article_highlights(a, 1, "sourdough fermentation acidity")  # fills the sentence cache
        hl = search.article_highlights(b, 1, "coral reefs recovered after the heatwave")
        sentences = {t[s:e] for (t,) in b.execute("SELECT text FROM chunks WHERE article_id = 1")
                     for s, e in split_sentences(t)}
        assert hl["semantic"] and all(s in sentences for h in hl["semantic"] for s in h["sentences"])

        # The same file can be in both libraries; deleting one copy leaves the other alone.
        assert _add(b, tmp_path / "sourdough.pdf") == 2
        sha = a.execute("SELECT sha256 FROM articles WHERE id = 1").fetchone()[0]
        ingest.delete_article(a, 1)
        assert not ingest.pdf_path(a, sha).exists() and ingest.pdf_path(b, sha).exists()
    finally:
        a.close()
        b.close()
    assert libraries.all_libraries() == [anna, bob]


def test_ingest_worker_takes_turns_between_libraries(tmp_path):
    worker = ingest.IngestWorker()
    anna, bob = tmp_path / "anna", tmp_path / "bob"
    for article_id in (1, 2, 3):
        worker.submit(anna, article_id)
    worker.submit(bob, 7)
    worker.submit(bob, 7)  # already waiting
    assert worker.queued(anna) == 3 and worker.queued(bob) == 1
    order = [worker._next() for _ in range(4)]
    assert order == [(anna, 1), (bob, 7), (anna, 2), (anna, 3)]
    assert worker.pending == {}


def test_single_user_library_is_migrated(data_dir, fake_ai, tmp_path):
    db.init_db(data_dir)  # the layout of earlier versions: data/library.db + data/pdfs/
    conn = db.connect(data_dir)
    _add(conn, make_pdf(tmp_path / "paper.pdf"))
    conn.close()
    with pytest.raises(RuntimeError, match="migrate"):
        libraries.require_no_legacy()

    dest = libraries.migrate_legacy("toon")
    assert dest == data_dir / "users" / "toon"
    libraries.require_no_legacy()
    conn = db.connect(dest)
    sha, title = conn.execute("SELECT sha256, title FROM articles").fetchone()
    assert title == "Sourdough Fermentation Dynamics" and ingest.pdf_path(conn, sha).exists()
    conn.close()
    with pytest.raises(RuntimeError, match="No single-user library"):
        libraries.migrate_legacy("toon")


def test_usernames_are_checked():
    assert libraries.check_username(" Toon ") == "toon"
    for bad in ("", "../etc", "a/b", ".hidden", "x" * 65):
        with pytest.raises(ValueError):
            libraries.check_username(bad)


def test_snapshot_while_in_use(data_dir, fake_ai, tmp_path):
    from articledb import accounts

    accounts.init()
    lib = libraries.library_dir("anna")
    db.init_db(lib)
    conn = db.connect(lib)
    _add(conn, make_pdf(tmp_path / "paper.pdf"))
    conn.execute("BEGIN IMMEDIATE")  # the server is in the middle of writing
    conn.execute("UPDATE articles SET title = 'half-written'")

    copies = libraries.snapshot(tmp_path / "backup")
    conn.rollback()
    conn.close()
    assert sorted(p.relative_to(tmp_path / "backup").as_posix() for p in copies) == [
        "accounts.db", "users/anna/library.db"]
    copy = db.connect(tmp_path / "backup" / "users" / "anna")
    assert [r[0] for r in copy.execute("SELECT title FROM articles")] == ["Sourdough Fermentation Dynamics"]
    copy.close()


def test_backup_with_files_is_complete(data_dir, fake_ai, tmp_path, monkeypatch):
    from articledb import accounts, trash

    accounts.init()
    lib = libraries.library_dir("anna")
    db.init_db(lib)
    conn = db.connect(lib)
    kept, gone = _add(conn, make_pdf(tmp_path / "a.pdf")), _add(conn, make_other_pdf(tmp_path / "b.pdf"))
    trash.move(conn, gone)
    stage = data_dir / ".backup-stage"
    libraries.snapshot_with_files(stage)
    sha = {r[0]: r[1] for r in conn.execute("SELECT id, sha256 FROM articles")}
    assert (stage / "users/anna/pdfs" / f"{sha[kept]}.pdf").samefile(lib / "pdfs" / f"{sha[kept]}.pdf")  # a link
    assert list((stage / "users/anna/trash/pdfs").glob("*.pdf"))  # the trash too
    assert not (stage / libraries.MISSING_LIST).exists()

    # An article deleted between the databases and the files: taken again, so the two agree.
    real_snapshot, calls = libraries.snapshot, []

    def snapshot_then_delete(dest):
        copies = real_snapshot(dest)
        if not calls:
            trash.move(conn, kept)
        calls.append(1)
        return copies

    monkeypatch.setattr(libraries, "snapshot", snapshot_then_delete)
    stage2 = data_dir / ".backup-stage-2"
    libraries.snapshot_with_files(stage2)
    assert len(calls) == 2 and not (stage2 / libraries.MISSING_LIST).exists()
    monkeypatch.setattr(libraries, "snapshot", real_snapshot)

    # A file missing from the library itself doesn't stop the backup, and is listed.
    restored = trash.restore_original(conn, kept, sha[kept])
    (lib / "pdfs" / f"{sha[kept]}.pdf").unlink()
    stage3 = data_dir / ".backup-stage-3"
    libraries.snapshot_with_files(stage3)
    assert f"users/anna/pdfs/{sha[kept]}.pdf" in (stage3 / libraries.MISSING_LIST).read_text()
    assert restored == kept
    conn.close()
    with pytest.raises(RuntimeError, match="not empty"):
        libraries.snapshot_with_files(stage3)


def test_folders(library, tmp_path):
    from articledb import folders

    paper = _add(library, make_pdf(tmp_path / "a.pdf"))
    other = _add(library, make_other_pdf(tmp_path / "c.pdf"))
    thesis = folders.create(library, "Thesis")
    ch1 = folders.create(library, "  Chapter   1 ", thesis["id"])
    folders.create(library, "Chapter 1")  # the same name elsewhere is fine
    assert ch1["name"] == "Chapter 1"
    with pytest.raises(ValueError, match="already"):
        folders.create(library, "chapter 1", thesis["id"])
    with pytest.raises(ValueError, match="into itself"):
        folders.update(library, thesis["id"], {"parent_id": ch1["id"]})
    with pytest.raises(KeyError):
        folders.create(library, "Orphan", 999)
    assert folders.paths(library)[ch1["id"]] == "Thesis › Chapter 1"
    assert folders.subtree(library, thesis["id"]) == {thesis["id"], ch1["id"]}

    # An article can be in several folders.
    assert folders.file_articles(library, [paper, other, paper, 999], "add", ch1["id"]) == {
        paper: [ch1["id"]], other: [ch1["id"]]}  # unknown ids are skipped
    assert folders.file_articles(library, [other], "add", thesis["id"])[other] == [thesis["id"], ch1["id"]]
    # Moving takes it out of the folder it is moved from (or all of them), and into the target.
    elsewhere = folders.create(library, "Elsewhere")["id"]
    assert folders.file_articles(library, [other], "move", elsewhere, {ch1["id"]})[other] == [thesis["id"], elsewhere]
    assert folders.file_articles(library, [other], "move", ch1["id"])[other] == [ch1["id"]]
    assert folders.file_articles(library, [other], "remove", from_folders={ch1["id"]})[other] == []
    folders.file_articles(library, [other], "add", elsewhere)
    assert folders.file_articles(library, [other], "move", None, {elsewhere})[other] == []  # to Unfiled: out of all
    with pytest.raises(KeyError):
        folders.file_articles(library, [paper], "add", 999)
    folders.file_articles(library, [other], "add", thesis["id"])
    folders.file_articles(library, [paper], "add", elsewhere)
    # Deleting a folder moves its contents up; no article is deleted, and names stay unique.
    folders.delete(library, thesis["id"])
    assert folders.folders_of(library, [paper, other]) == {paper: [ch1["id"], elsewhere], other: []}
    assert folders.get(library, ch1["id"]) == {"id": ch1["id"], "parent_id": None, "name": "Chapter 1 (2)"}
    # Deleting a folder outside the app (no move-up) takes its articles out of it, nothing dangles.
    library.execute("DELETE FROM folders WHERE id = ?", (ch1["id"],))
    assert folders.folders_of(library, [paper]) == {paper: [elsewhere]}


def test_organizing_in_one_go(library, tmp_path):
    from articledb import folders

    paper = _add(library, make_pdf(tmp_path / "a.pdf"))
    other = _add(library, make_other_pdf(tmp_path / "c.pdf"))
    thesis = folders.create(library, "Thesis")
    result = folders.organize(library, [("thesis > Methods", [paper]), ("Reading › Later", [other]), ("Empty", [])])
    assert result["created"] == ["thesis › Methods", "Reading", "Reading › Later", "Empty"]
    assert result["before"] == {paper: [], other: []}
    methods = folders.find(library, "Thesis › methods")
    assert folders.get(library, methods)["parent_id"] == thesis["id"]  # reuses the existing folder
    assert folders.find(library, "Methods") is None  # paths start at the top level
    later = folders.find(library, "Reading > Later")
    assert folders.folders_of(library, [paper, other]) == {paper: [methods], other: [later]}
    rows = folders.folders_of(library, [paper, other])

    # All or nothing: one bad entry and no folder is made, no article moves.
    for bad, message in (([("New", [paper]), ("Other", [999])], "No article with ID 999"),
                         ([("New", [paper]), ("", [paper])], "both for a folder and for no folder"),
                         ([("New", [paper]), ("A ›  › B", [other])], "needs a name")):
        with pytest.raises(ValueError, match=message):
            folders.organize(library, bad)
        assert folders.find(library, "New") is None
        assert folders.folders_of(library, [paper, other]) == rows
    with pytest.raises(ValueError, match="needs a folder path"):
        folders.organize(library, [(None, [paper])], mode="add")

    # Listed for two folders, an article ends up in exactly those two; "add" keeps the ones it has.
    result = folders.organize(library, [("Thesis › Methods", [paper]), ("Reading › Later", [paper])])
    assert result["before"][paper] == [methods] and result["after"][paper] == sorted([methods, later])
    fav = folders.organize(library, [("Favourites", [paper])], mode="add")["after"][paper]
    assert len(fav) == 3
    assert folders.organize(library, [("Reading › Later", [paper])])["after"][paper] == [later]
    folders.organize(library, [(None, [paper])])
    assert folders.folders_of(library, [paper]) == {paper: []}
    folders.delete_empty(library, folders.find(library, "Favourites"))

    # Only folders without articles (in them or below) can be deleted, subfolders and all.
    with pytest.raises(ValueError, match="still holds 1 article"):
        folders.delete_empty(library, folders.find(library, "Reading"))
    assert folders.delete_empty(library, thesis["id"]) == 2
    assert folders.find(library, "Thesis") is None and folders.find(library, "Reading › Later")


def test_quotes_are_found_despite_typography():
    from articledb import edits

    text, origin = edits._normalize("The ﬁrst  “wild” yeast—strains")
    assert text == 'the first "wild" yeast-strains'
    assert origin[text.index("first")] == 4 and origin[text.index("first") + 1] == 4  # one ligature, two letters
    assert edits._clean("doi", "doi: 10.1038/Nature14539.") == "10.1038/nature14539"
    with pytest.raises(ValueError, match="isn't a DOI"):
        edits._clean("doi", "nature14539")
