<h1 align="center">Article Library</h1>

<p align="center">
  <strong>You read it once. Find it again in seconds.</strong><br>
  A private, searchable home for your research articles, with your highlights, your colleagues and Claude all in one place.
</p>

<p align="center">
  <a href="#what-you-get">What you get</a> ·
  <a href="#ask-claude-get-the-page-number">Claude</a> ·
  <a href="#work-on-it-together">Teams</a> ·
  <a href="#try-it-on-your-computer">Try it</a> ·
  <a href="docs/GUIDE.md">Guide</a>
</p>

![The library: articles with their folders, tags and details](docs/images/library.png)

You know you've read it. Somewhere in a few hundred PDFs is the paragraph you need, and the file is called `1-s2.0-S0092867-main.pdf`.

Article Library reads every article you put in it, down to the section and the page. Ask a question in your own words, and it opens the right article at the right paragraph, already highlighted.

## What you get

### Search by what you mean

Ask *"how can I cheaply customise a large model?"* and the article on top is called *Low-Rank Adaptation of Large Language Models*. You didn't need to know that term. Exact words count too: every search combines both, and shows you the section and page of each hit.

You can also ask in another language. A question in Dutch or French can find the English article that answers it.

![Search results, with the matching passages, sections and pages](docs/images/search.png)

### Open the article where the answer is

No more scrolling through 40 pages. Your search words light up in yellow, and the sentences closest to your question in blue. Select any text to highlight it and add a note. Your notes become searchable too.

![An article opened from a search, with the matching sentences highlighted](docs/images/reader.png)

### Ask Claude, get the page number

Connect the library to [Claude](https://claude.ai) and ask it things like:

> *What do my articles say about residual connections? Cite sections and pages.*
>
> *Which of my papers disagree with this result?*
>
> *Suggest folders for everything I haven't filed yet.*

Claude searches and reads your own collection, and gives each source by section and page, with a link that opens the PDF at that passage. So you can check it.

It can also do the chores: filing articles, filling in missing details, adding highlights. Everything it changes is on the History page, and you can undo it.

### Work on it together

Start a shared project, invite your colleagues, and copy in the articles that matter. Everyone sees each other's highlights and notes, with a name and a colour per person. Your own library stays private.

![A shared project, with highlights and notes from two people](docs/images/project.png)

### And the small things that save an afternoon

- **Drop in your PDFs.** Title, authors, year and journal are looked up for you where possible.
- **Save web pages too.** Menus and ads are stripped away, and the page becomes an article like any other. It stays yours when the original disappears.
- **Cite in one click.** APA, Vancouver, Harvard, IEEE, Chicago, ACS or BibTeX.
- **No more doubles.** It notices when you already have an article, even as a preprint or another download.
- **Folders and tags.** One article can live in several folders.
- **Nothing is lost by accident.** Undo any change and restore deleted articles, for 30 days.

<table>
  <tr>
    <td width="34%"><img src="docs/images/phone.png" alt="Searching the library on a phone"></td>
    <td>
      <h3>On your phone as well</h3>
      <p>Search and read on the train. Save a page from Safari's share menu, and it is waiting in your library when you sit down.</p>
      <h3>Your articles stay yours</h3>
      <p>Search runs on your own computer or server, with no outside AI service involved. There are no ads and no trackers.</p>
      <p>Looking up an article's details sends only its DOI or arXiv number to a public register, and you can switch that off. Claude sees something only if you connect it, and then only what it looks up for you.</p>
    </td>
  </tr>
</table>

## Try it on your computer

You need [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com). Then, in a copy of this repository:

```bash
ollama pull bge-m3                         # the model that understands meaning
uv sync
uv run articledb account add anna --admin  # prints a sign-in link
uv run articledb serve                     # open http://localhost:8484
```

Open the sign-in link, choose a password, and drop in some PDFs. Saving web pages and shared projects are switched off at first; start with `ARTICLEDB_WEB_PAGES='*' ARTICLEDB_PROJECTS='*' uv run articledb serve` to turn them on.

**For a team**, run it on a server with Docker. [DEPLOY.md](DEPLOY.md) walks you through it, including nightly backups. Every person gets their own account and private library.

## Good to know

- Scanned PDFs without a text layer can't be searched; run them through OCR first.
- Figures aren't analysed, but their captions and the text around them are.
- Reading and indexing an article takes a moment: up to about a minute on a small server without a graphics card. It happens in the background.

## Learn more

- [The guide](docs/GUIDE.md): every feature, the Claude tools, all settings, and how it works inside
- [DEPLOY.md](DEPLOY.md): run it on a server, back it up, offer it to others

## Licence

Copyright © 2026 Toon Lambrechts. This program is free software: you can redistribute it and/or modify it under the terms of the [GNU Affero General Public License](LICENSE), version 3 or (at your option) any later version. It comes without any warranty. If you run a changed version for others, you must offer them its source code.

It builds on [PyMuPDF](https://pymupdf.readthedocs.io) (AGPL), [PDF.js](https://mozilla.github.io/pdf.js/) (Apache 2.0, included in `src/articledb/static/vendor`), [sqlite-vec](https://github.com/asg017/sqlite-vec), [Trafilatura](https://trafilatura.readthedocs.io) and [Ollama](https://ollama.com) with the bge-m3 model.

The article in the screenshots is Wei et al., [*Chain-of-Thought Prompting Elicits Reasoning in Large Language Models*](https://arxiv.org/abs/2201.11903), used under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); the highlights were added. The people in the screenshots are made up.
