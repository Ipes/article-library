import * as pdfjsLib from '/static/vendor/pdfjs/pdf.min.mjs';
import {
  api, debounce, esc, isDark, libraryUrl, metaLine, project, themeButton, toast, withProject,
} from './common.js';

pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';

const $ = (sel) => document.querySelector(sel);
const articleId = Number(location.pathname.split('/').filter(Boolean).pop());
const params = new URLSearchParams(location.search);
let query = params.get('q') || '';
const citedChunk = Number(params.get('chunk')) || null; // link from Claude: paint the cited passage
const scrollChunk = Number(params.get('at')) || null; // link from a library search result
const scrollAnnotation = Number(params.get('ann')) || null;
const hashPage = Number((location.hash.match(/page=(\d+)/) || [])[1]) || null;

const ZOOMS = [0.4, 0.5, 0.6, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
const EMPTY = { keyword: [], semantic: [], annotations: [], focus: null, terms: [], error: null };
const pagesEl = $('#pages');
const pages = []; // { index, page, viewport, el, hlLayer, textDiv, rendered, task }
let scale = 1;
let pdf = null;
const onPhone = () => matchMedia('(max-width: 640px)').matches;
const touch = () => matchMedia('(pointer: coarse)').matches;
let article = null;
let hl = EMPTY;
let observer = null;
let me = null; // the signed-in user ({ username, ... }); in a project, whose highlights are whose

// ---------- rendering ----------

async function buildPages() {
  observer?.disconnect();
  pages.forEach((p) => p.task?.cancel());
  pagesEl.innerHTML = '';
  for (let i = 0; i < pdf.numPages; i++) {
    const page = pages[i]?.page || (await pdf.getPage(i + 1));
    const viewport = page.getViewport({ scale });
    const el = document.createElement('div');
    el.className = 'page';
    el.dataset.index = i;
    el.style.width = `${viewport.width}px`;
    el.style.height = `${viewport.height}px`;
    el.style.setProperty('--scale-factor', viewport.scale);
    el.innerHTML = `<span class="page-num">${i + 1}</span><div class="hl-layer"></div><div class="textLayer"></div>`;
    pagesEl.appendChild(el);
    pages[i] = {
      index: i, page, viewport, el, rendered: false, task: null,
      hlLayer: el.querySelector('.hl-layer'), textDiv: el.querySelector('.textLayer'),
    };
  }
  observer = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) renderPage(pages[e.target.dataset.index]);
  }, { root: pagesEl, rootMargin: '900px 0px' });
  pages.forEach((p) => observer.observe(p.el));
}

async function renderPage(p) {
  if (p.rendered) return;
  p.rendered = true;
  const dpr = window.devicePixelRatio || 1;
  const canvas = document.createElement('canvas');
  canvas.width = Math.floor(p.viewport.width * dpr);
  canvas.height = Math.floor(p.viewport.height * dpr);
  canvas.style.width = `${p.viewport.width}px`;
  canvas.style.height = `${p.viewport.height}px`;
  p.el.prepend(canvas);
  p.task = p.page.render({
    canvasContext: canvas.getContext('2d'),
    viewport: p.viewport,
    transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
  });
  try {
    await p.task.promise;
  } catch (e) {
    if (e?.name !== 'RenderingCancelledException') console.error(e);
    return;
  }
  const textLayer = new pdfjsLib.TextLayer({
    textContentSource: p.page.streamTextContent(),
    container: p.textDiv,
    viewport: p.viewport,
  });
  await textLayer.render();
}

// ---------- highlights ----------

// Rects are [pageIndex, x0, y0, x1, y1] in PDF user space.
function toCss(p, r) {
  const [a, b, c, d] = p.viewport.convertToViewportRectangle([r[1], r[2], r[3], r[4]]);
  return { left: Math.min(a, c), top: Math.min(b, d), width: Math.abs(c - a), height: Math.abs(d - b) };
}

function box(r, cls, pad = 1) {
  const p = pages[r[0]];
  if (!p) return;
  const c = toCss(p, r);
  const d = document.createElement('div');
  d.className = `hl ${cls}`;
  d.style.cssText = `left:${c.left - pad}px;top:${c.top - pad}px;width:${c.width + 2 * pad}px;height:${c.height + 2 * pad}px`;
  p.hlLayer.appendChild(d);
}

function marginBars(rects) {
  const runs = [];
  for (const r of rects) {
    const last = runs[runs.length - 1];
    if (last && last.page === r[0] && Math.abs(last.x0 - r[1]) < 40) last.rects.push(r);
    else runs.push({ page: r[0], x0: r[1], rects: [r] });
  }
  for (const run of runs) {
    const p = pages[run.page];
    if (!p) continue;
    const cs = run.rects.map((r) => toCss(p, r));
    const top = Math.min(...cs.map((c) => c.top));
    const bottom = Math.max(...cs.map((c) => c.top + c.height));
    const left = Math.min(...cs.map((c) => c.left));
    const d = document.createElement('div');
    d.className = 'hl-bar';
    d.style.cssText = `left:${left - 9}px;top:${top}px;height:${bottom - top}px`;
    p.hlLayer.appendChild(d);
  }
}

function paint() {
  pages.forEach((p) => (p.hlLayer.innerHTML = ''));
  const matched = new Set(hl.annotations);
  for (const a of article.annotations) for (const r of a.rects) box(r, `${annClass(a)}${matched.has(a.id) ? ' matched' : ''}`);
  for (const s of hl.semantic) for (const r of s.rects) box(r, 'hl-sem');
  if (citedChunk && hl.focus) {
    for (const r of hl.focus.rects) box(r, 'hl-focus');
    marginBars(hl.focus.rects);
  }
  for (const k of hl.keyword) for (const r of k.rects) box(r, 'hl-kw', 0.5);
}

function scrollToRects(rects, flash = true) {
  if (!rects?.length) return;
  const p = pages[rects[0][0]];
  if (!p) return;
  const cs = rects.filter((r) => r[0] === p.index).map((r) => toCss(p, r));
  const top = Math.min(...cs.map((c) => c.top));
  const bottom = Math.max(...cs.map((c) => c.top + c.height));
  const left = Math.min(...cs.map((c) => c.left));
  const right = Math.max(...cs.map((c) => c.left + c.width));
  programmaticScrollUntil = Date.now() + 900;
  pagesEl.scrollTo({ top: p.el.offsetTop + top - 110, behavior: 'smooth' });
  if (!flash) return;
  const f = document.createElement('div');
  f.className = 'flash';
  f.style.cssText = `left:${left - 5}px;top:${top - 5}px;width:${right - left + 10}px;height:${bottom - top + 10}px`;
  p.hlLayer.appendChild(f);
  setTimeout(() => f.remove(), 1700);
}

function scrollToPage(n) {
  const p = pages[n - 1];
  if (p) pagesEl.scrollTo({ top: p.el.offsetTop - 12, behavior: 'smooth' });
}

async function loadHighlights() {
  const p = new URLSearchParams();
  if (query) p.set('q', query);
  const chunk = citedChunk || scrollChunk;
  if (chunk) p.set('chunk', chunk);
  if (!query && !chunk) {
    hl = EMPTY;
  } else {
    $('#n-matches').textContent = ' …';
    try {
      hl = await api(`/api/articles/${articleId}/highlights?${p}`);
    } catch (e) {
      hl = EMPTY;
      toast(`Highlighting failed: ${e.message}`);
    }
  }
  paint();
  renderMatches();
  buildMatchList();
}

// ---------- sidebar: matches ----------

function renderMatches() {
  const parts = [];
  if (citedChunk && hl.focus) {
    const f = hl.focus;
    parts.push(`<div class="panel-section"><h3>Cited passage</h3>
      <button class="match focus" data-focus="1">
        <div class="where"><span>${esc(f.label ? `${f.label} · ` : '')}${esc(f.section || '')}</span><span>p. ${f.page}</span></div>
        <div class="text">${esc(f.text)}</div>
      </button></div>`);
  }
  if (!query) {
    parts.push(`<p class="hint">Search within this article with the box above. Words you typed are highlighted in
      <mark>yellow</mark>; passages that match the meaning of your query in
      <span style="background:var(--sem);padding:0 3px;border-radius:2px">light blue</span>. Your highlights stay
      <span style="background:var(--hil);padding:0 3px;border-radius:2px">pink</span> and your annotations
      <span style="background:var(--ann);padding:0 3px;border-radius:2px">green</span>.</p>`);
  } else {
    parts.push('<div class="legend" style="margin-bottom:14px"><span class="l-kw">keyword</span><span class="l-sem">semantic</span><span class="l-hil">your highlights</span><span class="l-ann">your annotations</span></div>');
    if (hl.error) parts.push(`<div class="notice">Semantic highlighting unavailable — ${esc(hl.error)}</div>`);
    parts.push('<div class="panel-section"><h3>Semantic matches</h3>');
    parts.push(hl.semantic.length
      ? hl.semantic.map((s, i) => `<button class="match sem" data-sem="${i}">
          <div class="where"><span>${esc(s.label ? `${s.label} · ` : '')}${esc(s.section || '')}</span><span>p. ${s.page} · ${Math.round(s.similarity * 100)}%</span></div>
          <div class="text">${esc(s.sentences.join(' … '))}</div></button>`).join('')
      : '<p class="hint">No passages with a close semantic match.</p>');
    parts.push('</div><div class="panel-section"><h3>Keyword hits</h3>');
    const total = hl.keyword.reduce((n, k) => n + k.count, 0);
    parts.push(total
      ? `<p class="hint">${total} occurrence${total > 1 ? 's' : ''} of ${hl.terms.map((t) => `<mark>${esc(t)}</mark>`).join(', ')}</p>
         <div class="chips">${hl.keyword.map((k, i) => `<button class="chip kw" data-kw="${i}">p. ${k.page + 1} · ${k.count}</button>`).join('')}</div>`
      : `<p class="hint">${hl.terms.length ? 'No exact occurrences.' : 'No keywords in this query.'}</p>`);
    parts.push('</div>');
    const anns = article.annotations.filter((a) => hl.annotations.includes(a.id));
    if (anns.length) {
      parts.push('<div class="panel-section"><h3>Matching annotations</h3>');
      parts.push(anns.map(annotationCard).join(''));
      parts.push('</div>');
    }
  }
  $('#tab-matches').innerHTML = parts.join('');
  const n = hl.semantic.length + hl.annotations.length || hl.keyword.reduce((s, k) => s + k.count, 0);
  $('#n-matches').textContent = query ? ` ${n}` : '';
}

$('#tab-matches').addEventListener('click', (e) => {
  const t = e.target.closest('[data-sem],[data-kw],[data-focus],[data-ann]');
  if (!t) return;
  if (t.dataset.sem) scrollToRects(hl.semantic[t.dataset.sem].rects);
  else if (t.dataset.kw) scrollToRects(hl.keyword[t.dataset.kw].rects);
  else if (t.dataset.focus) scrollToRects(hl.focus.rects);
  else if (t.dataset.ann) annotationClick(e, t);
  if (!t.dataset.ann && onPhone()) setPanel(false); // the panel covers the pages there
});

// ---------- sidebar: notes & annotations ----------

// An annotation without a note is a highlight, painted in its own colour.
const annClass = (a) => (a.note ? 'hl-ann' : 'hl-hil');

/** In a project: whether this highlight is the signed-in member's own (only they can change it). */
const mine = (a) => !project || (me && a.member === me.username);

/** A colour of their own for each member, the same on every page. */
function personColor(name) {
  let h = 0;
  for (const ch of name || '') h = (h * 31 + ch.codePointAt(0)) % 360;
  return `hsl(${h} 55% 45%)`;
}

/** Who a highlight is by, in a project: a name with that member's colour (and Claude, if Claude made it). */
function whoChip(a) {
  const claude = a.author === 'claude';
  if (!project) return claude ? ' <span class="by-claude" title="Added by Claude at your request">Claude</span>' : '';
  const name = a.member || 'someone';
  const label = mine(a) ? 'you' : name;
  return ` <span class="who" style="--who:${personColor(name)}">${esc(label)}</span>`
    + (claude ? ` <span class="by-claude" title="Added by Claude at ${esc(label === 'you' ? 'your' : `${name}’s`)} request">Claude</span>` : '');
}

function annotationCard(a) {
  const action = mine(a) ? `<div class="actions"><button class="btn small ghost" data-edit="${a.id}">${a.note ? 'Edit' : 'Add note'}</button></div>` : '';
  return `<div class="match ${a.note ? 'ann' : 'hil'}" data-ann="${a.id}">
    <div class="where"><span>p. ${a.page + 1}${whoChip(a)}</span><span>${esc((a.updated_at || '').slice(0, 10))}</span></div>
    <div class="quote">“${esc(a.quote)}”</div>
    ${a.note ? `<div class="note">${esc(a.note)}</div>` : ''}
    ${action}
  </div>`;
}

/** In a project: the other members' notes on this article, below your own. */
function renderMemberNotes() {
  const box = $('#member-notes');
  const others = article.member_notes || [];
  box.hidden = !project;
  if (!project) return;
  box.innerHTML = others.length
    ? others.map((n) => `<div class="member-note">
        <div class="where"><span class="who" style="--who:${personColor(n.member)}">${esc(n.member)}</span>
          <span>${esc((n.updated_at || '').slice(0, 10))}</span></div>
        <div class="note">${esc(n.notes)}</div></div>`).join('')
    : '<p class="hint">No one else has written notes on this article yet.</p>';
}

function renderAnnotations() {
  const list = [...article.annotations].sort((a, b) => a.page - b.page || a.id - b.id);
  $('#n-notes').textContent = list.length ? ` ${list.length}` : '';
  $('#ann-hint').hidden = list.length > 0;
  $('#annotations').innerHTML = list.map(annotationCard).join('');
}

function annotationClick(e, card) {
  const ann = article.annotations.find((a) => a.id === Number(card.dataset.ann));
  if (!ann) return;
  if (e.target.closest('[data-edit]')) {
    const r = card.getBoundingClientRect();
    openPopover({ quote: ann.quote, note: ann.note, ann, anchor: { x: r.left - 350, y: r.top } });
  } else {
    scrollToRects(ann.rects);
  }
}

$('#annotations').addEventListener('click', (e) => {
  const card = e.target.closest('[data-ann]');
  if (card) annotationClick(e, card);
});

// Notes save one at a time, 0.9 s after typing stops, and at once when the page is left. Each save
// says what the notes were when this page last had them, so a newer version written elsewhere (another
// tab or device, or Claude) is never overwritten unseen. Until the server has them, the text is also
// kept in this browser, and offered again if the page is closed before it could be saved.
let notesBase = ''; // the notes as the server last had them
let notesSaving = null; // the save in flight
let notesConflict = false;
const draftKey = () => `notes-draft:${project ?? ''}:${articleId}`;

function keepDraft() {
  try { localStorage.setItem(draftKey(), JSON.stringify({ text: $('#notes').value, base: notesBase })); } catch { /* private mode */ }
}
function dropDraft() {
  try { localStorage.removeItem(draftKey()); } catch { /* private mode */ }
}

async function saveNotesNow() {
  if (notesConflict) return;
  if (notesSaving) { await notesSaving; return saveNotesNow(); } // one at a time, then the latest text
  const text = $('#notes').value;
  if (text === notesBase) { $('#notes-state').textContent = 'Saved'; dropDraft(); return; }
  $('#notes-state').textContent = 'Saving…';
  notesSaving = api(`/api/articles/${articleId}`, { method: 'PATCH', json: { notes: text, notes_base: notesBase } })
    .then((art) => {
      notesBase = art.notes ?? text;
      if ($('#notes').value === text) { $('#notes-state').textContent = 'Saved'; dropDraft(); }
    })
    .catch((e) => {
      if (e.status === 409) notesChangedElsewhere(e.detail.notes ?? '');
      else $('#notes-state').textContent = `Not saved: ${e.message} (kept in this browser)`;
    })
    .finally(() => { notesSaving = null; });
  await notesSaving;
}
const saveNotes = debounce(saveNotesNow, 900);

function notesChangedElsewhere(theirs) {
  notesConflict = true;
  keepDraft();
  $('#notes-state').textContent = 'Not saved';
  const box = $('#notes-conflict');
  box.hidden = false;
  box.querySelector('pre').textContent = theirs || '(empty)';
  box.onclick = (e) => {
    const choice = e.target.closest('[data-keep]')?.dataset.keep;
    if (!choice) return;
    const mine = $('#notes').value;
    if (choice === 'theirs') $('#notes').value = theirs;
    else if (choice === 'both') $('#notes').value = `${theirs.trimEnd()}\n\n${mine.trim()}`.trim();
    notesBase = theirs;
    notesConflict = false;
    box.hidden = true;
    saveNotesNow();
  };
}

$('#notes').addEventListener('input', () => {
  $('#notes-state').textContent = 'Editing…';
  keepDraft();
  if (!notesConflict) saveNotes();
});
// Leaving the page (or switching away on a phone): save now, without waiting for the pause.
function flushNotes() {
  const text = $('#notes').value;
  if (notesConflict || text === notesBase || notesSaving) return;
  api(`/api/articles/${articleId}`, { method: 'PATCH', keepalive: true, json: { notes: text, notes_base: notesBase } })
    .then((art) => { notesBase = art.notes ?? text; if ($('#notes').value === text) dropDraft(); })
    .catch(() => { /* the draft stays in this browser */ });
}
window.addEventListener('pagehide', flushNotes);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flushNotes(); });

/** After loading: offer notes that were typed here but never reached the server. */
function restoreDraft() {
  let draft = null;
  try { draft = JSON.parse(localStorage.getItem(draftKey())); } catch { /* none */ }
  if (!draft || draft.text === notesBase) { dropDraft(); return; }
  $('#notes').value = draft.text;
  if (draft.base === notesBase) { // nothing changed on the server meanwhile: just save it
    $('#notes-state').textContent = 'Restored what you typed last time';
    saveNotesNow();
  } else {
    notesChangedElsewhere(notesBase);
  }
}

// ---------- sidebar: info ----------

function renderInfo() {
  $('#doc-title').textContent = article.title || '';
  $('#doc-title').title = `${article.title}\n${metaLine(article).replace(/&amp;/g, '&')}`;
  document.title = article.title || 'Article';
  $('#m-title').value = article.title || '';
  $('#m-authors').value = (article.authors || []).join('\n');
  $('#m-year').value = article.year || '';
  $('#m-journal').value = article.journal || '';
  $('#m-doi').value = article.doi || '';
  $('#m-tags').value = (article.tags || []).join(', ');
  $('#outline').innerHTML = (article.sections || []).map((s) => `
    <a href="#" data-page="${s.page_start}" class="${s.kind === 'references' ? 'refs' : ''}"
       style="padding-left:${Math.max(0, s.level - 1) * 14}px">${esc(s.title)}<span class="pg">p. ${s.page_start}</span></a>`).join('')
    || '<p class="hint">No sections detected.</p>';
  const added = (article.added_at || '').slice(0, 10);
  if (article.source_type === 'web' && article.url) {
    const host = new URL(article.url).hostname.replace(/^www\./, '');
    $('#file-info').innerHTML = `Web page saved ${esc(added)} from <a href="${esc(article.url)}" target="_blank"
      rel="noopener noreferrer">${esc(host)}</a>${article.published ? ` · published ${esc(article.published)}` : ''}
      · ${article.page_count ?? '?'} pages as PDF`;
  } else {
    $('#file-info').textContent = `${article.filename || ''} · ${article.page_count ?? '?'} pages · added ${added}`;
  }
  for (const a of [$('#download'), $('#file-download')]) a.href = withProject(`/api/articles/${articleId}/pdf?download=1`);
}

$('#outline').addEventListener('click', (e) => {
  const a = e.target.closest('[data-page]');
  if (!a) return;
  e.preventDefault();
  scrollToPage(Number(a.dataset.page));
  if (onPhone()) setPanel(false);
});

$('#meta-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const year = parseInt($('#m-year').value, 10);
  const body = {
    title: $('#m-title').value.trim(),
    authors: $('#m-authors').value.split('\n').map((s) => s.trim()).filter(Boolean),
    year: Number.isFinite(year) ? year : null,
    journal: $('#m-journal').value.trim() || null,
    doi: $('#m-doi').value.trim() || null,
    tags: $('#m-tags').value.split(',').map((s) => s.trim()).filter(Boolean),
  };
  try {
    await api(`/api/articles/${articleId}`, { method: 'PATCH', json: body });
    article = await api(`/api/articles/${articleId}`); // duplicate status may change with title/DOI edits
    renderInfo();
    showBanner();
    Object.keys(citeCache).forEach((k) => delete citeCache[k]);
    loadCitation();
    $('#meta-state').textContent = 'Saved';
  } catch (err) {
    $('#meta-state').textContent = `Not saved: ${err.message}`;
  }
});

$('#reindex').addEventListener('click', async () => {
  await api(`/api/articles/${articleId}/reindex`, { method: 'POST' });
  toast('Re-indexing… highlights refresh when done.');
  const poll = async () => {
    const a = await api(`/api/articles/${articleId}`);
    if (a.status === 'queued' || a.status === 'processing') return setTimeout(poll, 1500);
    article = a;
    renderInfo();
    showBanner();
    loadHighlights();
    toast(a.status === 'ready' ? 'Re-indexed.' : `Indexing failed: ${a.error}`);
  };
  setTimeout(poll, 1500);
});

$('#delete').addEventListener('click', async () => {
  if (!confirm(`Move “${article.title}” to the trash? You can restore it, with its highlights and notes, for 30 days.`)) return;
  try {
    await api(`/api/articles/${articleId}`, { method: 'DELETE' });
  } catch (e) {
    toast(`Not deleted: ${e.message}`, 6000);
    return;
  }
  location.href = libraryUrl();
});

function showBanner() {
  const b = $('#banner');
  b.className = 'banner';
  b.hidden = false;
  if (article.status !== 'ready') {
    b.textContent = article.status === 'error'
      ? `Indexing failed: ${article.error}`
      : 'This article is still being indexed — search and highlights will work once it is done.';
  } else if (article.duplicate) {
    const d = article.duplicate;
    b.classList.add('dup');
    b.innerHTML = `<span><strong>Possible duplicate.</strong> This looks like the same article as
        <a href="${withProject(`/article/${d.id}`)}">${esc(d.title)}</a> (${metaLine(d)}, added ${esc((d.added_at || '').slice(0, 10))})
        — ${esc(d.reason)}.</span>
      <span class="banner-actions">
        <button class="btn small" data-dup="keep" title="Not a duplicate: remove the warning">Keep both</button>
        <button class="btn small danger" data-dup="delete">Delete this copy</button>
      </span>`;
  } else {
    b.hidden = true;
  }
}

$('#banner').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-dup]');
  if (!btn) return;
  if (btn.dataset.dup === 'keep') {
    await api(`/api/articles/${articleId}/keep-both`, { method: 'POST' });
    article = await api(`/api/articles/${articleId}`);
    showBanner();
    toast(article.duplicate ? 'Kept — but it also resembles another article.' : 'Marked as not a duplicate.');
  } else {
    const n = article.annotations.length;
    const extra = n ? ` Its ${n} annotation${n > 1 ? 's go' : ' goes'} with it.` : '';
    if (!confirm(`Move this copy of “${article.title}” to the trash?${extra} The other copy stays, and this one can be restored for 30 days.`)) return;
    try {
      await api(`/api/articles/${articleId}`, { method: 'DELETE' });
    } catch (err) {
      toast(`Not deleted: ${err.message}`, 6000);
      return;
    }
    location.href = withProject(`/article/${article.duplicate.id}`);
  }
});

// ---------- citation ----------

const citeCache = {};
let citeStylesLoaded = false;

function preferredStyle() {
  try { return localStorage.getItem('citeStyle') || 'apa'; } catch { return 'apa'; }
}

async function loadCitation() {
  const sel = $('#cite-style');
  if (!citeStylesLoaded) {
    citeStylesLoaded = true;
    const styles = await api('/api/citation-styles');
    sel.innerHTML = styles.map((s) => `<option value="${s.key}">${esc(s.label)}</option>`).join('');
    sel.value = styles.some((s) => s.key === preferredStyle()) ? preferredStyle() : 'apa';
  }
  const style = sel.value;
  const box = $('#cite-text');
  box.classList.toggle('bibtex', style === 'bibtex');
  if (!citeCache[style]) {
    box.textContent = 'Formatting…';
    $('#cite-source').textContent = '';
    try {
      citeCache[style] = await api(`/api/articles/${articleId}/citation?style=${style}`);
    } catch (e) {
      box.textContent = `Could not format citation: ${e.message}`;
      return;
    }
  }
  if (sel.value !== style) return; // style changed while loading
  const c = citeCache[style];
  box.textContent = c.text;
  $('#cite-source').textContent = c.source === 'doi'
    ? 'Formatted from the DOI by doi.org, with full publication details.'
    : 'Built from the details below' + (article.doi && !article.doi.startsWith('10.48550/') ? ' (doi.org was not reachable).' : '.');
}

$('#cite-style').addEventListener('change', () => {
  try { localStorage.setItem('citeStyle', $('#cite-style').value); } catch { /* private mode */ }
  loadCitation();
});

$('#cite-copy').addEventListener('click', async () => {
  const text = $('#cite-text').textContent;
  const btn = $('#cite-copy');
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const range = document.createRange(); // fallback when the clipboard API is unavailable
    range.selectNodeContents($('#cite-text'));
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    document.execCommand('copy');
    getSelection().removeAllRanges();
  }
  btn.textContent = 'Copied ✓';
  setTimeout(() => (btn.textContent = 'Copy'), 1500);
});

// ---------- tabs ----------

function showTab(name, focus = false) {
  document.querySelectorAll('.tabs [role="tab"]').forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;
    if (on && focus) b.focus();
  });
  document.querySelectorAll('.tab-panel').forEach((p) => (p.hidden = p.id !== `tab-${name}`));
  if (name === 'info') loadCitation();
}
document.querySelectorAll('.tabs [role="tab"]').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));
// Arrow keys move between the tabs (and Home/End to the first and last), as in any tab list.
document.querySelector('.tab-list').addEventListener('keydown', (e) => {
  const tabs = [...document.querySelectorAll('.tabs [role="tab"]')];
  const i = tabs.indexOf(document.activeElement);
  if (i < 0) return;
  const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
  if (next === undefined) return;
  e.preventDefault();
  showTab(tabs[(next + tabs.length) % tabs.length].dataset.tab, true);
});

// ---------- selecting text & annotating ----------

let pending = null; // new annotation: { rects, quote }
let editing = null; // existing annotation being edited

function selectionRects(range) {
  const raw = [...range.getClientRects()].filter((r) => r.width >= 1 && r.height >= 1);
  if (!raw.length) return [];
  const heights = raw.map((r) => r.height).sort((a, b) => a - b);
  const median = heights[Math.floor(heights.length / 2)];
  const rects = [];
  for (const cr of raw) {
    if (cr.height > median * 2.5) continue; // pdf.js helper elements
    const cx = cr.left + cr.width / 2;
    const cy = cr.top + cr.height / 2;
    const p = pages.find((pg) => {
      const b = pg.el.getBoundingClientRect();
      return cx >= b.left && cx <= b.right && cy >= b.top && cy <= b.bottom;
    });
    if (!p) continue;
    const b = p.el.getBoundingClientRect();
    const [ax, ay] = p.viewport.convertToPdfPoint(cr.left - b.left, cr.top - b.top);
    const [bx, by] = p.viewport.convertToPdfPoint(cr.right - b.left, cr.bottom - b.top);
    rects.push([p.index, Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)]);
  }
  // Merge pieces of the same line into one rectangle.
  rects.sort((a, b) => a[0] - b[0] || b[4] - a[4] || a[1] - b[1]);
  const merged = [];
  for (const r of rects) {
    const last = merged[merged.length - 1];
    if (last && last[0] === r[0]) {
      const overlap = Math.min(last[4], r[4]) - Math.max(last[2], r[2]);
      const h = Math.min(last[4] - last[2], r[4] - r[2]);
      if (overlap > 0.5 * h && r[1] - last[3] < 12) {
        last[1] = Math.min(last[1], r[1]);
        last[2] = Math.min(last[2], r[2]);
        last[3] = Math.max(last[3], r[3]);
        last[4] = Math.max(last[4], r[4]);
        continue;
      }
    }
    merged.push([...r]);
  }
  return merged.map((r) => r.map((v, i) => (i === 0 ? v : Math.round(v * 10) / 10)));
}

function checkSelection() {
  const btn = $('#select-actions');
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.toString().trim() || !pagesEl.contains(sel.anchorNode)) {
    btn.hidden = true;
    return;
  }
  const range = sel.getRangeAt(0);
  const rects = selectionRects(range);
  if (!rects.length) {
    btn.hidden = true;
    return;
  }
  pending = { rects, quote: sel.toString().replace(/\s+/g, ' ').trim() };
  const last = [...range.getClientRects()].filter((r) => r.width > 0).pop();
  const below = touch() ? 30 : 6; // on touch screens, clear the selection handle under the last line
  btn.style.left = `${Math.max(8, Math.min(window.innerWidth - 220, last.right + 6))}px`;
  btn.style.top = `${Math.max(8, Math.min(window.innerHeight - 40, last.bottom + below))}px`;
  btn.hidden = false;
}

// A drag that starts or ends a letter or two inside a word grows to take in the whole word, so a slightly
// missed click doesn't cut off the "S" of "Somewhere". Only inside one text node: pdf.js gives each run of
// text its own span, and words rarely cross them.
const WORD_CHAR = /[\p{L}\p{N}'’-]/u;
function snapSelectionToWords() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount !== 1 || !pagesEl.contains(sel.anchorNode)) return;
  const range = sel.getRangeAt(0);
  const { startContainer: sc, endContainer: ec } = range;
  let start = range.startOffset;
  let end = range.endOffset;
  if (sc.nodeType === Node.TEXT_NODE) {
    while (start > 0 && WORD_CHAR.test(sc.data[start - 1]) && WORD_CHAR.test(sc.data[start] ?? '')) start--;
  }
  if (ec.nodeType === Node.TEXT_NODE) {
    while (end < ec.data.length && WORD_CHAR.test(ec.data[end]) && WORD_CHAR.test(ec.data[end - 1] ?? '')) end++;
  }
  if (start === range.startOffset && end === range.endOffset) return;
  const backwards = sel.anchorNode === ec && sel.anchorOffset === range.endOffset;
  if (backwards) sel.setBaseAndExtent(ec, end, sc, start); // keep the direction the user dragged in
  else sel.setBaseAndExtent(sc, start, ec, end);
}

document.addEventListener('mouseup', (e) => {
  if (e.target.closest('#popover, #select-actions')) return;
  // Mouse only: on touch screens, moving the selection under the user's drag handles would fight them.
  setTimeout(() => { snapSelectionToWords(); checkSelection(); }, 10);
});
// Touch screens select by long-press and drag handles, without a mouseup. The delay also lets a tap on the
// buttons land before the selection it collapses hides them.
document.addEventListener('selectionchange', debounce(() => {
  if ($('#popover').hidden) checkSelection();
}, 300));
pagesEl.addEventListener('scroll', () => ($('#select-actions').hidden = true), { passive: true });

$('#select-actions').addEventListener('mousedown', (e) => e.preventDefault()); // keep the selection
$('#annotate-btn').addEventListener('click', () => {
  const bar = $('#select-actions');
  bar.hidden = true;
  if (!pending) return;
  openPopover({ quote: pending.quote, anchor: { x: parseFloat(bar.style.left) - 30, y: parseFloat(bar.style.top) + 4 } });
});
$('#highlight-btn').addEventListener('click', highlightSelection);

async function highlightSelection() {
  $('#select-actions').hidden = true;
  if (!pending) return;
  try {
    await createAnnotation('');
  } catch (e) {
    toast(`Could not highlight: ${e.message}`);
    return;
  }
  pending = null;
  afterAnnotationChange();
}

async function createAnnotation(note) {
  const created = await api(`/api/articles/${articleId}/annotations`, {
    method: 'POST', json: { rects: pending.rects, quote: pending.quote, note },
  });
  article.annotations.push(created);
  window.getSelection().removeAllRanges();
}

function afterAnnotationChange() {
  paint();
  renderAnnotations();
  if (query) renderMatches();
}

// Clicking an existing annotation in the PDF opens it.
pagesEl.addEventListener('click', (e) => {
  if (!window.getSelection().isCollapsed) return;
  const pageEl = e.target.closest('.page');
  if (!pageEl) return;
  const p = pages[pageEl.dataset.index];
  const b = pageEl.getBoundingClientRect();
  const [x, y] = p.viewport.convertToPdfPoint(e.clientX - b.left, e.clientY - b.top);
  const ann = article.annotations.find((a) => a.rects.some(
    (r) => r[0] === p.index && x >= r[1] - 1 && x <= r[3] + 1 && y >= r[2] - 1 && y <= r[4] + 1,
  ));
  if (ann) openPopover({ quote: ann.quote, note: ann.note, ann, anchor: { x: e.clientX + 12, y: e.clientY + 12 } });
});

function openPopover({ quote, note = '', ann = null, anchor }) {
  const pop = $('#popover');
  editing = ann;
  if (ann) pending = null;
  $('#pop-quote').textContent = quote || '';
  $('#pop-note').value = note || '';
  const own = !ann || mine(ann);
  $('#pop-delete').hidden = !ann || !own;
  $('#pop-save').hidden = !own;
  $('#pop-note').readOnly = !own;
  $('#pop-note').placeholder = own ? 'Your note (optional)' : 'No note';
  $('#pop-who').hidden = own;
  $('#pop-cancel').textContent = own ? 'Cancel' : 'Close';
  document.querySelector('#popover .kbd-hint').hidden = !own;
  if (!own) $('#pop-who').innerHTML = `${ann.note ? 'Annotation' : 'Highlight'} by${whoChip(ann)}. Only they can change it.`;
  pop.classList.toggle('hil', Boolean(ann && !ann.note));
  pop.hidden = false;
  const h = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - 348, anchor.x))}px`;
  pop.style.top = `${Math.max(8, Math.min(window.innerHeight - h - 8, anchor.y))}px`;
  $('#pop-note').focus();
}

function closePopover() {
  $('#popover').hidden = true;
  editing = null;
  pending = null;
}

async function savePopover() {
  if (editing && !mine(editing)) { // someone else's: nothing to save
    closePopover();
    return;
  }
  const note = $('#pop-note').value.trim();
  try {
    if (editing) {
      const updated = await api(`/api/annotations/${editing.id}`, { method: 'PATCH', json: { note } });
      Object.assign(editing, updated);
    } else if (pending) {
      await createAnnotation(note);
      toast(note ? 'Annotation saved' : 'Highlight saved');
    }
  } catch (e) {
    toast(`Could not save: ${e.message}`);
    return;
  }
  closePopover();
  afterAnnotationChange();
}

$('#pop-save').addEventListener('click', savePopover);
$('#pop-cancel').addEventListener('click', closePopover);
$('#pop-delete').addEventListener('click', async () => {
  if (!editing || !confirm(`Delete this ${editing.note ? 'annotation' : 'highlight'}?`)) return;
  await api(`/api/annotations/${editing.id}`, { method: 'DELETE' });
  article.annotations = article.annotations.filter((a) => a.id !== editing.id);
  closePopover();
  afterAnnotationChange();
});
$('#pop-note').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) savePopover();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    const busy = !$('#popover').hidden || !$('#select-actions').hidden;
    closePopover();
    $('#select-actions').hidden = true;
    if (busy) return;
    if (document.body.classList.contains('panel-open')) setPanel(false);
    else if (reader && !document.fullscreenElement) exitReader();
    return;
  }
  const typing = e.target instanceof Element && e.target.closest('input, textarea, select, [contenteditable]');
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if ((e.key === 'h' || e.key === 'H') && !$('#select-actions').hidden) {
    e.preventDefault();
    highlightSelection();
  } else if (e.key === 'f' || e.key === 'F') {
    e.preventDefault();
    reader ? exitReader() : enterReader();
  } else if (e.key === '/') {
    e.preventDefault();
    revealBar();
    $('#q').focus();
    $('#q').select();
  }
});

// ---------- stepping through matches ----------

let matchList = []; // all matches (semantic passages and keyword hits) in reading order
let matchIndex = -1;
let programmaticScrollUntil = 0;
let scrolledByUser = true;

function buildMatchList() {
  const items = hl.semantic.map((s) => ({ rects: s.rects, page: s.rects[0]?.[0] ?? 0, order: s.order ?? 0, semantic: s }));
  const insideSemantic = (r) => hl.semantic.some((s) => s.rects.some(
    (q) => q[0] === r[0] && r[1] >= q[1] - 2 && r[3] <= q[3] + 2 && r[2] >= q[2] - 2 && r[4] <= q[4] + 2,
  ));
  for (const k of hl.keyword) {
    k.rects.forEach((r, i) => {
      if (!insideSemantic(r)) items.push({ rects: [r], page: r[0], order: k.order?.[i] ?? i });
    });
  }
  matchList = items.filter((m) => m.rects.length).sort((a, b) => a.page - b.page || a.order - b.order);
  matchIndex = -1;
  scrolledByUser = true;
  updateMatchNav();
}

function updateMatchNav() {
  const n = matchList.length;
  $('#match-nav').hidden = !query || !n;
  $('#match-count').textContent = matchIndex >= 0 ? `${matchIndex + 1} / ${n}` : `${n} match${n === 1 ? '' : 'es'}`;
}

function matchTop(m) {
  const p = pages[m.page];
  return p ? p.el.offsetTop + toCss(p, m.rects[0]).top : 0;
}

function gotoMatch(i) {
  if (!matchList.length) return;
  matchIndex = (i + matchList.length) % matchList.length;
  scrollToRects(matchList[matchIndex].rects);
  scrolledByUser = false;
  updateMatchNav();
}

function stepMatch(dir) {
  if (!matchList.length) return;
  if (scrolledByUser || matchIndex < 0) {
    // continue from what is on screen rather than from the last match visited
    const y = pagesEl.scrollTop + 110;
    const idx = dir > 0
      ? matchList.findIndex((m) => matchTop(m) > y + 4)
      : matchList.findLastIndex((m) => matchTop(m) < y - 4);
    gotoMatch(idx >= 0 ? idx : dir > 0 ? 0 : matchList.length - 1);
  } else {
    gotoMatch(matchIndex + dir);
  }
}

pagesEl.addEventListener('scroll', () => {
  if (Date.now() > programmaticScrollUntil) scrolledByUser = true;
}, { passive: true });
$('#match-next').addEventListener('click', () => stepMatch(1));
$('#match-prev').addEventListener('click', () => stepMatch(-1));
$('#q').addEventListener('keydown', (e) => {
  // Enter on an unchanged query steps to the next match (Shift+Enter: previous), like find-in-page
  if (e.key === 'Enter' && $('#q').value.trim() === query && query && matchList.length) {
    e.preventDefault();
    stepMatch(e.shiftKey ? -1 : 1);
  }
});

// ---------- reader mode ----------

let reader = false;
let barTimer = null;

function revealBar(ms = 2200) {
  if (!reader) return;
  document.body.classList.add('bar-visible');
  clearTimeout(barTimer);
  barTimer = setTimeout(function hide() {
    if ($('#topbar').matches(':hover') || $('#topbar').contains(document.activeElement)) {
      barTimer = setTimeout(hide, 800);
    } else {
      document.body.classList.remove('bar-visible');
    }
  }, ms);
}

function setPanel(open) {
  document.body.classList.toggle('panel-open', open);
  $('#panel-toggle').classList.toggle('on', open);
}

async function enterReader() {
  if (reader) return;
  reader = true;
  document.body.classList.add('reader');
  $('#reader-toggle').title = 'Leave reader mode (F or Esc)';
  $('#reader-toggle').setAttribute('aria-label', 'Leave reader mode');
  try {
    if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
  } catch { /* fullscreen not allowed: still use the reader layout */ }
  pagesEl.focus({ preventScroll: true }); // arrow keys / space scroll the pages
  const hint = document.createElement('div');
  hint.className = 'reader-hint';
  hint.textContent = 'Reader mode — move the mouse to the top for search & tools · / to search · Esc to leave';
  document.body.appendChild(hint);
  setTimeout(() => (hint.style.opacity = '0'), 3200);
  setTimeout(() => hint.remove(), 3800);
}

function exitReader() {
  if (!reader) return;
  reader = false;
  document.body.classList.remove('reader', 'bar-visible');
  setPanel(false);
  $('#reader-toggle').title = 'Reader mode — full screen (F)';
  $('#reader-toggle').setAttribute('aria-label', 'Enter reader mode');
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
}

$('#reader-toggle').addEventListener('click', () => (reader ? exitReader() : enterReader()));
document.addEventListener('fullscreenchange', () => {
  if (!document.fullscreenElement && reader) exitReader(); // Esc in full screen leaves reader mode too
});
document.addEventListener('mousemove', (e) => {
  if (reader && e.clientY < 64) revealBar();
});
pagesEl.addEventListener('click', () => { // touch screens have no mouse to reveal the bar: a tap does
  if (reader && matchMedia('(hover: none)').matches && window.getSelection().isCollapsed) revealBar(3500);
});
$('#panel-toggle').addEventListener('click', () => setPanel(!document.body.classList.contains('panel-open')));
$('#panel-close').addEventListener('click', () => setPanel(false));

// ---------- page colours in dark mode ----------

function pageColorSetting() {
  try { return localStorage.getItem('pageColors') || 'dark'; } catch { return 'dark'; }
}

function updatePageColors() {
  const dark = isDark();
  const darkPages = dark && pageColorSetting() === 'dark';
  pagesEl.classList.toggle('dark-pages', darkPages);
  const btn = $('#page-colors');
  btn.hidden = !dark;
  btn.classList.toggle('on', darkPages);
  btn.title = darkPages ? 'Pages: dark — click for the original colours (better for figures)' : 'Pages: original colours — click for dark pages';
  btn.setAttribute('aria-label', btn.title);
}

$('#page-colors').addEventListener('click', () => {
  try { localStorage.setItem('pageColors', pageColorSetting() === 'dark' ? 'original' : 'dark'); } catch { /* private mode */ }
  updatePageColors();
});
window.addEventListener('themechange', updatePageColors);
themeButton($('#theme-toggle'));
updatePageColors();

// ---------- search & zoom ----------

$('#search-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  query = $('#q').value.trim();
  const url = new URL(location.href);
  if (query) url.searchParams.set('q', query);
  else url.searchParams.delete('q');
  url.searchParams.delete('at');
  history.replaceState({}, '', url);
  updateBackLink();
  if (!reader) showTab('matches');
  await loadHighlights();
  // start at the best semantic match, else the first keyword hit
  const best = matchList.findIndex((m) => m.semantic === hl.semantic[0]);
  if (matchList.length) gotoMatch(best >= 0 ? best : 0);
});

/** In a project, always in view: whose library this is, so nobody mistakes it for their own. */
async function showSharedLabel() {
  const label = $('#shared-label');
  label.hidden = false;
  label.href = `/projects/${project}`;
  label.textContent = 'Shared project';
  try {
    const p = (await api('/api/projects')).find((x) => x.id === project);
    if (p) {
      label.innerHTML = `Shared<span class="shared-name"> · ${esc(p.name)}</span>`;
      label.setAttribute('aria-label', `Shared project: ${p.name}`);
      label.title = `This article is in the shared project “${p.name}” (${p.member_count} members): they see your highlights and notes here.`;
    }
  } catch { /* the label still says it is shared */ }
}

function updateBackLink() {
  const back = $('#back');
  const fromSearch = params.get('q') && (scrollChunk || !citedChunk);
  back.textContent = fromSearch ? '← Results' : '← Library';
  back.href = fromSearch ? withProject(`/?q=${encodeURIComponent(params.get('q'))}`) : libraryUrl();
}

function updateZoomLabel() {
  $('#zoom-level').textContent = `${Math.round(scale * 100)}%`;
}

async function setZoom(next) {
  if (!next || Math.abs(next - scale) < 0.001) return;
  const ratio = pagesEl.scrollTop / Math.max(1, pagesEl.scrollHeight);
  scale = next;
  updateZoomLabel();
  await buildPages();
  paint();
  pagesEl.scrollTop = ratio * pagesEl.scrollHeight;
}
$('#zoom-in').addEventListener('click', () => setZoom(ZOOMS.find((z) => z > scale + 0.01)));
$('#zoom-out').addEventListener('click', () => setZoom([...ZOOMS].reverse().find((z) => z < scale - 0.01)));

// ---------- start ----------

async function init() {
  $('#q').value = query;
  updateBackLink();
  const loading = pdfjsLib.getDocument({ url: withProject(`/api/articles/${articleId}/pdf`) }).promise;
  loading.catch(() => {}); // a web page that isn't saved yet has no PDF; handled below
  try {
    [article, me] = await Promise.all([api(`/api/articles/${articleId}`), api('/api/me').catch(() => null)]);
    if (article.source_type === 'web' && article.sha256.startsWith('web:')) {
      waitForWebPage();
      return;
    }
    pdf = await loading;
  } catch (e) {
    pagesEl.innerHTML = `<p class="hint" style="text-align:center">Could not open this article: ${esc(e.message)}</p>`;
    return;
  }
  renderInfo();
  showBanner();
  renderAnnotations();
  $('#notes').value = article.notes || '';
  notesBase = article.notes || '';
  restoreDraft();
  if (project) {
    $('#notes-title').firstChild.textContent = 'Your notes (shared) ';
    $('#notes').placeholder = 'Your notes on this article. The other members of the project can read them.';
    showSharedLabel();
  }
  renderMemberNotes();

  const first = await pdf.getPage(1);
  const width = first.getViewport({ scale: 1 }).width;
  const margin = onPhone() ? 16 : 90; // room for the page numbers, which phones leave out
  scale = Math.min(1.4, Math.max(0.4, (pagesEl.clientWidth - margin) / width));
  updateZoomLabel();
  await buildPages();
  await loadHighlights();

  if (scrollAnnotation) {
    const ann = article.annotations.find((a) => a.id === scrollAnnotation);
    showTab('notes');
    if (ann) scrollToRects(ann.rects);
  } else if (citedChunk && hl.focus?.rects.length) {
    scrollToRects(hl.focus.rects);
  } else if (scrollChunk) {
    const s = hl.semantic.find((m) => m.chunk_id === scrollChunk);
    scrollToRects(s ? s.rects : hl.focus?.rects);
  } else if (params.get('tab') === 'notes') {
    showTab('notes');
  } else if (hashPage) {
    scrollToPage(hashPage);
  } else if (hl.semantic.length) {
    scrollToRects(hl.semantic[0].rects, false);
  }
}

/** A web page that is still being saved (or whose saving failed): wait, or offer to try again. */
function waitForWebPage() {
  document.title = article.title || 'Web page';
  $('#doc-title').textContent = article.title || '';
  const failed = article.status === 'error';
  pagesEl.innerHTML = `<div class="hint" style="text-align:center;margin-top:48px">
    ${failed ? `Saving this page failed: ${esc(article.error || 'unknown error').replace('Account page', '<a href="/account#capture">Account page</a>')}` : 'This web page is still being saved…'}
    <p><a href="${esc(article.url)}" target="_blank" rel="noopener noreferrer">${esc(article.url)}</a></p>
    ${failed ? '<button class="btn small" id="retry-web" type="button">Try again</button>' : ''}</div>`;
  const poll = async () => {
    const a = await api(`/api/articles/${articleId}`);
    if (a.status === 'ready') location.reload();
    else if (a.status === 'error') { article = a; waitForWebPage(); } else setTimeout(poll, 2000);
  };
  if (failed) {
    $('#retry-web').addEventListener('click', async () => {
      await api(`/api/articles/${articleId}/reindex`, { method: 'POST' });
      article = { ...article, status: 'queued' };
      waitForWebPage();
    });
  } else {
    setTimeout(poll, 2000);
  }
}

init();
