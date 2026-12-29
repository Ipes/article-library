import {
  accountLink, api, esc, marked, metaLine, ollamaStatus, project, themeButton, toast, withProject,
} from './common.js';

const $ = (sel) => document.querySelector(sel);
const OPEN_KEY = project ? `folders-open:${project}` : 'folders-open'; // folder ids differ per library
const state = {
  articles: [], filter: '', tag: '', sort: 'added', ...sessionFilters(), onlyDupes: false, tagEditing: null,
  folders: [], folder: 'all', withSub: stored('with-subfolders', false), expanded: new Set(stored(OPEN_KEY, [])),
  folderEditing: null, selected: new Set(), lastChecked: null,
};
const TAG_ICON = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" '
  + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0'
  + 'L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8Z"/><circle cx="7.5" cy="7.5" r="1.5"/></svg>';
const icon = (paths, cls = '') => `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" `
  + `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
const FOLDER_ICON = icon('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>');
const ALL_ICON = icon('<path d="M4 6h16M4 12h16M4 18h16"/>');
const INBOX_ICON = icon('<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5h13L22 12v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6Z"/>');
const CHEVRON = icon('<path d="m9 6 6 6-6 6"/>');
const PLUS = icon('<path d="M12 5v14M5 12h14"/>');
const PENCIL = icon('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>');
const TRASH = icon('<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>');
const COPY = icon('<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>');
const ART_TYPE = 'application/x-articledb-articles';
const FOLDER_TYPE = 'application/x-articledb-folder';
let draggingFolder = null;
const TOUCH = matchMedia('(hover: none)').matches; // phones and tablets: no dragging onto folders, no Alt key
const unfinished = new Set(); // ids still being processed, to announce duplicates once they finish
let pollTimer = null;
let webPages = false; // this account can save web pages
let projectsOn = false; // this account can use shared projects
let projectList = []; // the projects you are in: [{ id, name, role, member_count }]
const BUSY = ['queued', 'fetching', 'processing'];
const PAGE = 200; // rows drawn at a time: thousands at once make the page slow
let shown = PAGE;
let shownFor = ''; // the view `shown` belongs to; another folder, filter or order starts at the top again

function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}

function store(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private window */ }
}

// Filters live for the tab, so coming back from an article keeps them but a new visit starts clean.
function sessionFilters() {
  try { return JSON.parse(sessionStorage.getItem('library-filters')) ?? {}; } catch { return {}; }
}

function rememberView() {
  try {
    sessionStorage.setItem('library-filters', JSON.stringify({ filter: state.filter, tag: state.tag, sort: state.sort }));
    sessionStorage.setItem('library-url', location.pathname + location.search);
  } catch { /* private window */ }
}

// ---------- folders ----------

async function loadFolders() {
  state.folders = await api('/api/folders');
  if (typeof state.folder === 'number' && !folderById(state.folder)) state.folder = 'all';
}

const folderById = (id) => state.folders.find((f) => f.id === id);
const childrenOf = (parentId) => state.folders.filter((f) => f.parent_id === parentId);

function folderPath(id) {
  const names = [];
  const seen = new Set();
  for (let f = folderById(id); f && !seen.has(f.id); f = folderById(f.parent_id)) {
    seen.add(f.id);
    names.unshift(f);
  }
  return names;
}

const pathText = (id) => folderPath(id).map((f) => f.name).join(' › ');

function descendants(id) {
  const out = new Set([id]);
  for (const queue = [id]; queue.length;) {
    for (const child of childrenOf(queue.shift())) {
      if (!out.has(child.id)) { out.add(child.id); queue.push(child.id); }
    }
  }
  return out;
}

/** Folders in tree order, with their depth: for the "Move to" menu. */
function flatFolders(parentId = null, depth = 0) {
  return childrenOf(parentId).flatMap((f) => [{ ...f, depth }, ...flatFolders(f.id, depth + 1)]);
}

function folderFilter() {
  if (state.folder === 'all') return null;
  if (state.folder === 'unfiled') return (a) => !a.folder_ids.length;
  const ids = viewedFolders();
  return (a) => a.folder_ids.some((id) => ids.has(id));
}

/** The folders whose articles the list shows: the open folder, plus its subfolders when included. */
const viewedFolders = () => (state.withSub ? descendants(state.folder) : new Set([state.folder]));

function setFolderPane(open) { // on narrow screens the tree folds into one line
  $('#folder-pane').classList.toggle('open', open);
  $('#folder-toggle').setAttribute('aria-expanded', open);
}

function selectFolder(folder) {
  setFolderPane(false);
  state.folder = folder;
  state.selected.clear();
  if (typeof folder === 'number') {
    folderPath(folder).slice(0, -1).forEach((f) => state.expanded.add(f.id));
    store(OPEN_KEY, [...state.expanded]);
  }
  history.pushState({}, '', withProject(folder === 'all' ? '/' : `/?folder=${folder}`));
  renderList();
}

function renderFolders() {
  const typing = document.querySelector('.folder-input');
  const pending = typing && { value: typing.value, focused: document.activeElement === typing };
  const counts = new Map();
  let unfiled = 0;
  for (const a of state.articles) {
    for (const id of a.folder_ids) counts.set(id, (counts.get(id) || 0) + 1);
    if (!a.folder_ids.length) unfiled++;
  }
  const edit = state.folderEditing;
  const nameInput = (value) => `<input class="folder-input" value="${esc(value)}" aria-label="Folder name" maxlength="200">`;
  const special = (key, label, glyph, count) => `
    <div class="folder-item special${state.folder === key ? ' selected' : ''}" data-folder="${key}">
      <span class="twisty"></span>
      <button class="folder-name" data-open="${key}">${glyph}<span>${label}</span></button>
      <span class="folder-count">${count || ''}</span>
    </div>`;
  const rows = [
    special('all', 'All articles', ALL_ICON, state.articles.length),
    special('unfiled', 'Unfiled', INBOX_ICON, unfiled),
    '<div class="folder-sep"></div>',
  ];
  const walk = (parentId, depth) => {
    if (edit?.mode === 'new' && edit.parent === parentId) {
      rows.push(`<div class="folder-item editing" style="--depth:${depth}"><span class="twisty"></span>${FOLDER_ICON}${nameInput('')}</div>`);
    }
    for (const f of childrenOf(parentId)) {
      const open = state.expanded.has(f.id);
      const hasKids = childrenOf(f.id).length > 0 || (edit?.mode === 'new' && edit.parent === f.id);
      const renaming = edit?.mode === 'rename' && edit.id === f.id;
      rows.push(`
        <div class="folder-item${state.folder === f.id ? ' selected' : ''}${renaming ? ' editing' : ''}" data-folder="${f.id}"
             draggable="${!renaming}" style="--depth:${depth}">
          <button class="twisty" data-toggle="${f.id}" ${hasKids ? '' : 'disabled'} aria-expanded="${open}"
                  aria-label="${open ? 'Collapse' : 'Expand'} ${esc(f.name)}">${CHEVRON}</button>
          ${renaming ? FOLDER_ICON + nameInput(f.name)
            : `<button class="folder-name" data-open="${f.id}" title="${esc(pathText(f.id))}">${FOLDER_ICON}<span>${esc(f.name)}</span></button>`}
          <span class="folder-count">${counts.get(f.id) || ''}</span>
          <span class="folder-actions">
            <button data-act="new" title="New subfolder" aria-label="New subfolder in ${esc(f.name)}">${PLUS}</button>
            <button data-act="rename" title="Rename" aria-label="Rename ${esc(f.name)}">${PENCIL}</button>
            ${copyTargets().length ? `<button data-act="copy" title="Copy to another library" aria-label="Copy ${esc(f.name)} to another library">${COPY}</button>` : ''}
            <button data-act="delete" class="danger" title="Delete folder" aria-label="Delete ${esc(f.name)}">${TRASH}</button>
          </span>
        </div>`);
      if (open || (edit?.mode === 'new' && edit.parent === f.id)) walk(f.id, depth + 1);
    }
  };
  walk(null, 0);
  if (!state.folders.length && !edit) {
    rows.push(`<p class="folder-hint">Create folders with + to file your articles. ${TOUCH
      ? 'Tick articles and use “Move to”, or “Add to” to put them in more than one folder.'
      : 'Drag articles onto a folder, or select them and use “Move to”. An article can be in several folders: hold Alt (⌥ on a Mac) while dropping, or use “Add to”.'}</p>`);
  }
  $('#folder-tree').innerHTML = rows.join('');
  const input = document.querySelector('.folder-input');
  if (input) {
    if (pending) input.value = pending.value;
    if (!pending || pending.focused) {
      input.focus();
      if (!pending) input.select();
    }
  }
}

function renderFolderHead() {
  const title = $('#folder-title');
  $('#folder-toggle-label').textContent = state.folder === 'all' ? 'All articles'
    : state.folder === 'unfiled' ? 'Unfiled' : pathText(state.folder);
  if (state.folder === 'all') title.textContent = 'All articles';
  else if (state.folder === 'unfiled') title.textContent = 'Unfiled';
  else {
    const path = folderPath(state.folder);
    title.innerHTML = path.map((f, i) => (i < path.length - 1
      ? `<button class="crumb" data-open="${f.id}">${esc(f.name)}</button><span class="crumb-sep">›</span>`
      : esc(f.name))).join('');
  }
  const hasSub = typeof state.folder === 'number' && childrenOf(state.folder).length > 0;
  $('#with-sub-label').hidden = !hasSub;
  $('#with-sub').checked = state.withSub;
}

function startFolderEdit(edit) {
  setFolderPane(true);
  state.folderEditing = edit;
  if (edit.mode === 'new' && edit.parent !== null) {
    state.expanded.add(edit.parent);
    store(OPEN_KEY, [...state.expanded]);
  }
  renderFolders();
}

async function commitFolderEdit(value) {
  const edit = state.folderEditing;
  if (!edit) return;
  state.folderEditing = null;
  const name = value.trim();
  try {
    if (edit.mode === 'new' && name) {
      await api('/api/folders', { method: 'POST', json: { name, parent_id: edit.parent } });
    } else if (edit.mode === 'rename' && name && name !== folderById(edit.id)?.name) {
      await api(`/api/folders/${edit.id}`, { method: 'PATCH', json: { name } });
    }
  } catch (e) {
    toast(e.message, 5000);
  }
  await loadFolders();
  renderList();
}

async function deleteFolder(id) {
  const f = folderById(id);
  const where = f.parent_id ? `“${pathText(f.parent_id)}”` : 'the top level';
  if (!confirm(`Delete the folder “${f.name}”? Its articles and subfolders move to ${where}. No articles are deleted, and articles stay in their other folders.`)) return;
  try {
    await api(`/api/folders/${id}`, { method: 'DELETE' });
  } catch (e) {
    toast(`Could not delete the folder: ${e.message}`);
    return;
  }
  if (state.folder === id) {
    state.folder = f.parent_id ?? 'all';
    history.replaceState({}, '', withProject(state.folder === 'all' ? '/' : `/?folder=${state.folder}`));
  }
  await loadFolders();
  await loadArticles();
}

async function moveFolder(id, parentId) {
  try {
    await api(`/api/folders/${id}`, { method: 'PATCH', json: { parent_id: parentId } });
    if (parentId !== null) state.expanded.add(parentId);
    store(OPEN_KEY, [...state.expanded]);
  } catch (e) {
    toast(e.message, 5000);
  }
  await loadFolders();
  renderList();
}

/**
 * File articles. "move": out of the folder being viewed (from "All articles": out of every folder)
 * and into `folderId`; moving to null (Unfiled) takes them out of every folder. "add": into
 * `folderId` as well, keeping their other folders. "remove": out of the folder being viewed.
 */
async function fileArticles(ids, action, folderId = null) {
  const viewing = typeof state.folder === 'number' ? state.folder : null;
  const n = ids.length;
  const what = `${n} article${n === 1 ? '' : 's'}`;
  try {
    const res = await api('/api/articles/move', {
      method: 'POST',
      json: { ids, action, folder_id: folderId, from_folder_id: viewing, with_subfolders: state.withSub },
    });
    for (const a of state.articles) if (res.folders[a.id]) a.folder_ids = res.folders[a.id];
    const target = folderId ? `“${pathText(folderId)}”` : '';
    if (action === 'add') toast(`Added ${what} to ${target}${n === 1 ? '; it stays' : '; they stay'} in any other folders`);
    else if (action === 'remove') toast(`Removed ${what} from “${pathText(viewing)}”`);
    else if (folderId === null) toast(`Took ${what} out of every folder`);
    else toast(`Moved ${what} to ${target}`);
    state.selected.clear();
  } catch (e) {
    toast(`Could not ${action === 'add' ? 'add' : action === 'remove' ? 'remove' : 'move'}: ${e.message}`);
  }
  renderList();
}

// ---------- library list ----------

let loading = 0; // the newest load; an older answer that arrives later is dropped

async function loadArticles() {
  const mine = ++loading;
  clearTimeout(pollTimer);
  const articles = await api('/api/articles');
  if (mine !== loading) return;
  state.articles = articles;
  noticeFinished(articles);
  renderTagOptions();
  renderList();
  pollAgain(articles.some((a) => BUSY.includes(a.status)));
}

function noticeFinished(articles) {
  for (const a of articles) {
    if (BUSY.includes(a.status)) {
      unfinished.add(a.id);
    } else if (unfinished.delete(a.id) && a.duplicate_of) {
      toast(`“${a.title}” looks like a duplicate of “${a.duplicate_title}” (${a.duplicate_reason}). It is marked in the list.`, 9000);
    }
  }
}

function pollAgain(busy, seconds = 2) {
  clearTimeout(pollTimer);
  if (busy) pollTimer = setTimeout(() => refreshArticles().catch(() => pollAgain(true, 10)), seconds * 1000);
}

/** Brings the list up to date with what changed since, rather than loading all of it again. */
async function refreshArticles() {
  const mine = ++loading;
  const since = state.articles.reduce((last, a) => (a.updated_at > last ? a.updated_at : last), '');
  if (!since) return loadArticles();
  const { articles, total, busy } = await api(`/api/articles/changes?since=${encodeURIComponent(since)}`);
  if (mine !== loading) return undefined;
  const at = new Map(state.articles.map((a, i) => [a.id, i]));
  let changed = false;
  for (const a of articles) {
    if (!at.has(a.id)) {
      state.articles.push(a);
      changed = true;
    } else if (JSON.stringify(state.articles[at.get(a.id)]) !== JSON.stringify(a)) {
      state.articles[at.get(a.id)] = a;
      changed = true;
    }
  }
  if (state.articles.length !== total) return loadArticles(); // some were deleted elsewhere
  noticeFinished(articles);
  if (changed) {
    renderTagOptions();
    renderList();
  }
  pollAgain(busy > 0);
  return undefined;
}

function allTags() {
  return [...new Set(state.articles.flatMap((a) => a.tags))].sort((a, b) => a.localeCompare(b));
}

function renderTagOptions() {
  const tags = allTags();
  $('#all-tags').innerHTML = tags.map((t) => `<option value="${esc(t)}"></option>`).join('');
  const sel = $('#tag-filter');
  if (!tags.includes(state.tag)) state.tag = '';
  sel.innerHTML = '<option value="">All tags</option>' + tags.map((t) => `<option ${t === state.tag ? 'selected' : ''}>${esc(t)}</option>`).join('');
  sel.hidden = tags.length === 0;
}

function articlesInFolder() {
  const inFolder = folderFilter();
  return inFolder ? state.articles.filter(inFolder) : state.articles;
}

function visibleArticles() {
  const f = state.filter.toLowerCase();
  let list = articlesInFolder().filter((a) => {
    if (state.onlyDupes && !a.duplicate_of) return false;
    if (state.tag && !a.tags.includes(state.tag)) return false;
    if (!f) return true;
    const hay = [a.title, a.authors.join(' '), a.year, a.journal, a.tags.join(' '), a.filename, a.url].join(' ').toLowerCase();
    return f.split(/\s+/).every((w) => hay.includes(w));
  });
  const by = {
    added: (a, b) => (b.added_at || '').localeCompare(a.added_at || '') || b.id - a.id,
    year: (a, b) => (b.year || 0) - (a.year || 0),
    title: (a, b) => (a.title || '').localeCompare(b.title || ''),
    author: (a, b) => (a.authors[0]?.split(' ').pop() || '~').localeCompare(b.authors[0]?.split(' ').pop() || '~'),
  }[state.sort];
  return list.sort(by);
}

function statusBadge(a) {
  if (a.status === 'ready') return a.source_type === 'web' ? '<span>web page</span>' : `<span>${a.page_count ?? '?'} pages</span>`;
  if (a.status === 'error') return `<span class="badge error" title="${esc(a.error)}">failed</span>`;
  const label = { queued: 'queued', fetching: 'saving page…' }[a.status] || 'indexing…';
  return `<span class="badge processing">${label}</span>`;
}

function renderList() {
  if (!$('#library-view').hidden) rememberView();
  const dupes = state.articles.filter((a) => a.duplicate_of).length;
  if (!dupes) state.onlyDupes = false;
  const notice = $('#dup-notice');
  notice.hidden = !dupes;
  notice.innerHTML = state.onlyDupes
    ? `Showing ${dupes} possible duplicate${dupes > 1 ? 's' : ''}. Open one to keep it or delete it. <a href="#" data-dupes="off">Show all articles</a>`
    : `⚠ ${dupes} article${dupes > 1 ? 's look' : ' looks'} like ${dupes > 1 ? 'duplicates' : 'a duplicate'} of articles already in ${esc(here())}. <a href="#" data-dupes="on">Review</a>`;
  const list = visibleArticles();
  const scope = articlesInFolder();
  const visible = new Set(list.map((a) => a.id));
  for (const id of state.selected) if (!visible.has(id)) state.selected.delete(id); // act only on what is shown
  $('#empty').hidden = state.articles.length > 0;
  $('#count').textContent = scope.length ? `${list.length} of ${scope.length} article${scope.length === 1 ? '' : 's'}` : '';
  const folderEmpty = $('#folder-empty');
  folderEmpty.hidden = !(state.articles.length && !scope.length);
  folderEmpty.textContent = state.folder === 'unfiled' ? 'Every article is in a folder.'
    : `No articles in this folder yet. ${TOUCH ? 'Tick articles in another folder' : 'Drag articles onto it in the sidebar, or select them'} and use “Move to” or “Add to”.`;
  renderFolders();
  renderFolderHead();
  renderBulkBar(list);
  // Re-rendering (e.g. while polling) must not lose a half-typed tag.
  const typing = document.querySelector('.tag-input');
  const pending = typing && { id: state.tagEditing, value: typing.value, focused: document.activeElement === typing };
  const view = JSON.stringify([state.folder, state.withSub, state.filter, state.tag, state.sort, state.onlyDupes]);
  if (view !== shownFor) [shown, shownFor] = [PAGE, view];
  const more = $('#show-more');
  more.hidden = list.length <= shown;
  more.textContent = `Show more (${list.length - shown} left)`;
  $('#article-list').innerHTML = list.slice(0, shown).map((a) => `
    <div class="article-row${a.duplicate_of ? ' is-dup' : ''}${state.selected.has(a.id) ? ' selected' : ''}" data-id="${a.id}">
      <input type="checkbox" class="row-check" ${state.selected.has(a.id) ? 'checked' : ''} aria-label="Select “${esc(a.title || a.filename)}”">
      <div class="article-title"><a class="row-link" href="${withProject(`/article/${a.id}`)}">${esc(a.title || a.filename)}</a></div>
      <div class="article-side">
        ${a.duplicate_of ? '<span class="badge dup">possible duplicate</span>' : ''}
        ${statusBadge(a)}
        ${a.annotation_count ? `<span class="badge">${a.annotation_count} annotation${a.annotation_count > 1 ? 's' : ''}</span>` : ''}
        ${a.has_notes ? '<span class="badge">notes</span>' : ''}
      </div>
      <div class="article-meta">${metaLine(a) || esc(a.filename || a.url || '')}</div>
      ${a.duplicate_of ? `<div class="dup-reason">Same article as “${esc(a.duplicate_title)}”? — ${esc(a.duplicate_reason)}</div>` : ''}
      <div class="tags">
        ${a.folder_ids.filter((id) => id !== state.folder && folderById(id))
          .map((id) => `<button class="folder-chip" data-open="${id}" title="Open this folder">${FOLDER_ICON}${esc(pathText(id))}</button>`).join('')}
        ${a.tags.map((t) => `<span class="tag"><button class="tag-name" data-filter-tag="${esc(t)}" title="Show only “${esc(t)}”">${esc(t)}</button><button class="tag-x" data-remove-tag="${esc(t)}" title="Remove tag" aria-label="Remove tag ${esc(t)}">×</button></span>`).join('')}
        <button class="tag-add" title="Add a tag" aria-label="Add a tag">${TAG_ICON}${a.tags.length ? '' : '<span>Add tag</span>'}</button>
      </div>
    </div>`).join('');
  if (state.tagEditing && list.some((a) => a.id === state.tagEditing)) {
    openTagEditor(state.tagEditing, pending?.value || '', pending ? pending.focused : true);
  }
}

function showMore() {
  shown += PAGE;
  renderList();
}
$('#show-more').addEventListener('click', showMore);
if ('IntersectionObserver' in window) { // scrolling near the end shows more by itself
  new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) showMore(); }, { rootMargin: '600px' })
    .observe($('#show-more'));
}

function renderBulkBar(list) {
  const n = state.selected.size;
  $('#bulk-bar').hidden = !list.length;
  const all = $('#select-all');
  all.checked = n > 0 && n === list.length;
  all.indeterminate = n > 0 && n < list.length;
  $('#select-label').textContent = n ? `${n} selected` : `Select all ${list.length}`;
  $('#bulk-actions').hidden = !n;
  if (!n) return;
  const indent = (depth) => '\u00a0\u00a0\u00a0'.repeat(depth);
  const options = flatFolders().map((f) => `<option value="${f.id}">${indent(f.depth)}${esc(f.name)}</option>`).join('');
  const newFolder = `<option value="new">New folder${typeof state.folder === 'number' ? ' here' : ''}…</option>`;
  $('#move-to').innerHTML = '<option value="">Move to…</option>' + options
    + '<option value="none">Unfiled (out of every folder)</option>' + newFolder;
  $('#add-to').innerHTML = '<option value="">Add to…</option>' + options + newFolder;
  $('#copy-selected').hidden = !copyTargets().length;
  const remove = $('#remove-from');
  remove.hidden = typeof state.folder !== 'number';
  if (!remove.hidden) remove.textContent = `Remove from “${folderById(state.folder)?.name ?? ''}”`;
}

function setSelected(id, on) {
  if (on) state.selected.add(id);
  else state.selected.delete(id);
}

// ---------- tagging from the list ----------

function openTagEditor(id, value = '', focus = true) {
  const row = document.querySelector(`.article-row[data-id="${id}"]`);
  const btn = row?.querySelector('.tag-add');
  if (!btn) return;
  state.tagEditing = id;
  const input = document.createElement('input');
  input.className = 'tag-input';
  input.setAttribute('list', 'all-tags');
  input.placeholder = 'tag, then ↵';
  input.value = value;
  input.setAttribute('aria-label', 'New tag');
  btn.replaceWith(input);
  if (focus) input.focus();
}

async function saveTags(id, tags) {
  const article = state.articles.find((a) => a.id === id);
  const before = article.tags;
  article.tags = tags;
  try {
    const updated = await api(`/api/articles/${id}`, { method: 'PATCH', json: { tags } });
    article.tags = updated.tags;
  } catch (e) {
    article.tags = before;
    toast(`Could not save tags: ${e.message}`);
  }
  renderTagOptions();
  renderList();
}

async function addTags(id, text) {
  const article = state.articles.find((a) => a.id === id);
  const known = allTags();
  const tags = [...article.tags];
  for (let t of text.split(',').map((s) => s.trim().replace(/\s+/g, ' ')).filter(Boolean)) {
    t = known.find((k) => k.toLowerCase() === t.toLowerCase()) || t; // reuse the existing spelling
    if (!tags.some((k) => k.toLowerCase() === t.toLowerCase())) tags.push(t);
  }
  if (tags.length !== article.tags.length) await saveTags(id, tags);
}

$('#article-list').addEventListener('click', (e) => {
  const row = e.target.closest('.article-row');
  if (!row) return;
  const id = Number(row.dataset.id);
  if (e.target.closest('.row-check')) {
    const on = e.target.checked;
    const ids = visibleArticles().map((a) => a.id);
    const from = ids.indexOf(state.lastChecked);
    if (e.shiftKey && from >= 0) { // shift-click: the whole range between the two
      const to = ids.indexOf(id);
      ids.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((i) => setSelected(i, on));
    } else {
      setSelected(id, on);
    }
    state.lastChecked = id;
    renderList();
  } else if (e.target.closest('[data-open]')) {
    selectFolder(Number(e.target.closest('[data-open]').dataset.open));
  } else if (e.target.closest('.tag-add')) {
    openTagEditor(id);
  } else if (e.target.closest('[data-remove-tag]')) {
    const tag = e.target.closest('[data-remove-tag]').dataset.removeTag;
    saveTags(id, state.articles.find((a) => a.id === id).tags.filter((t) => t !== tag));
  } else if (e.target.closest('[data-filter-tag]')) {
    state.tag = e.target.closest('[data-filter-tag]').dataset.filterTag;
    renderTagOptions();
    renderList();
  }
});

$('#article-list').addEventListener('keydown', async (e) => {
  const input = e.target.closest('.tag-input');
  if (!input) return;
  if (e.key === 'Enter' || e.key === ',') {
    e.preventDefault();
    const value = input.value;
    input.value = '';
    await addTags(state.tagEditing, value); // the editor stays open for the next tag
  } else if (e.key === 'Escape') {
    state.tagEditing = null;
    renderList();
  }
});

$('#article-list').addEventListener('focusout', (e) => {
  const input = e.target.closest('.tag-input');
  if (!input) return;
  const id = state.tagEditing;
  const value = input.value;
  setTimeout(() => { // let a click on another control land first
    if (document.activeElement?.classList.contains('tag-input')) return;
    state.tagEditing = null;
    if (value.trim()) addTags(id, value);
    else renderList();
  }, 120);
});

// ---------- search ----------

function articleLink(articleId, q, match) {
  const p = new URLSearchParams({ q });
  if (match?.kind === 'annotation') p.set('ann', match.annotation_id);
  else if (match?.kind === 'note') p.set('tab', 'notes');
  else if (match) p.set('at', match.chunk_id);
  return withProject(`/article/${articleId}?${p}`);
}

async function runSearch(q) {
  $('#library-view').hidden = true;
  $('#results-view').hidden = false;
  $('#results-title').textContent = 'Searching…';
  $('#results').innerHTML = '';
  let data;
  try {
    data = await api(`/api/search?q=${encodeURIComponent(q)}`);
  } catch (e) {
    $('#results-title').textContent = `Search failed: ${e.message}`;
    return;
  }
  const n = data.results.length;
  const scope = `in all of ${here()}${state.folder !== 'all' ? ', not only the open folder' : ''}`;
  $('#results-title').textContent = n ? `${n} article${n > 1 ? 's' : ''} ${scope} match “${q}”` : `No matches for “${q}” ${scope}`;
  const notice = $('#results-notice');
  notice.hidden = !data.semantic_error;
  notice.textContent = data.semantic_error ? `Showing keyword matches only — ${data.semantic_error}` : '';
  $('#results').innerHTML = data.results.map((r) => {
    const a = r.article;
    const c = r.counts;
    const counts = [
      c.keyword ? `<span class="badge c-kw">${c.keyword} keyword</span>` : '',
      c.semantic ? `<span class="badge c-sem">${c.semantic} semantic</span>` : '',
      c.notes ? `<span class="badge c-ann">${c.notes} in ${project ? 'notes' : 'your notes'}</span>` : '',
    ].join('');
    const snippets = r.matches.map((m) => {
      const cls = m.kind === 'annotation' || m.kind === 'note' ? 'ann' : m.similarity ? 'sem' : 'kw';
      const where = m.kind === 'note' ? (project ? m.section || 'Notes' : 'Your notes')
        : m.kind === 'annotation' ? `${project ? 'Annotation' : 'Your annotation'} · p. ${m.page}`
        : `${m.label ? m.label + ' · ' : ''}${m.section || ''} · p. ${m.page}`;
      const sim = cls === 'sem' ? ' · similar meaning' : cls === 'kw' ? ' · same words' : '';
      return `<a class="snippet ${cls}" href="${articleLink(a.id, q, m)}">
        <span class="where">${esc(where)}${sim}</span>${marked(m.snippet.text, m.snippet.marks)}</a>`;
    }).join('');
    return `<article class="result">
      <div class="result-head">
        <div class="grow">
          <div class="article-title"><a href="${articleLink(a.id, q)}">${esc(a.title)}</a></div>
          <div class="article-meta">${metaLine(a)}</div>
          <div class="counts">${counts}${a.duplicate_of ? '<span class="badge dup">possible duplicate</span>' : ''}</div>
        </div>
        <div class="relevance" title="Relative relevance"><div style="width:${Math.max(6, r.score * 100)}%"></div></div>
      </div>
      <div class="snippets">${snippets}</div>
    </article>`;
  }).join('');
}

async function route() {
  const params = new URLSearchParams(location.search);
  const q = params.get('q') || '';
  const folder = params.get('folder');
  $('#q').value = q;
  if (q.trim()) {
    runSearch(q.trim());
  } else {
    $('#results-view').hidden = true;
    $('#library-view').hidden = false;
    state.folder = folder === 'unfiled' ? 'unfiled' : /^\d+$/.test(folder || '') ? Number(folder) : 'all';
    state.selected.clear();
    try {
      await loadFolders();
      if (typeof state.folder === 'number') folderPath(state.folder).slice(0, -1).forEach((f) => state.expanded.add(f.id));
    } catch (e) {
      toast(`Could not load folders: ${e.message}`);
    }
    loadArticles();
  }
}

// ---------- upload ----------
// Files wait in a queue and go up a few at a time, so a dropped connection costs one batch,
// not the whole drop, and no request comes near Cloudflare's 100 MB limit.

const MAX_FILE_BYTES = 95e6;  // the same limit as config.MAX_UPLOAD_MB on the server
const BATCH_FILES = 5;
const BATCH_BYTES = 40e6;
const RETRY_DELAYS = [3, 10];  // seconds to wait before the second and third attempt
const upload = {
  queue: [], running: false, xhr: null, cancelled: false, hideTimer: null,
  files: 0, filesDone: 0, bytes: 0, bytesDone: 0, current: 0, added: 0, problems: [], retryNote: '',
};

const mb = (bytes) => `${(bytes / 1e6).toFixed(bytes < 10e6 ? 1 : 0)} MB`;

function uploadFiles(files) {
  const folderId = typeof state.folder === 'number' && !location.search.includes('q=') ? state.folder : null;
  clearTimeout(upload.hideTimer);
  if (!upload.running) {
    Object.assign(upload, { files: 0, filesDone: 0, bytes: 0, bytesDone: 0, current: 0, added: 0, problems: [], cancelled: false, full: false });
  }
  for (const file of files) {
    if (!(file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'))) {
      upload.problems.push({ name: file.name, reason: 'only PDF files can be added' });
    } else if (file.size > MAX_FILE_BYTES) {
      upload.problems.push({ name: file.name, reason: `${mb(file.size)}: files over ${mb(MAX_FILE_BYTES)} can't be uploaded` });
    } else {
      upload.queue.push({ file, folderId });
      upload.files += 1;
      upload.bytes += file.size;
    }
  }
  renderUpload();
  if (!upload.running) runUploads();
}

function nextBatch() {
  const batch = [upload.queue.shift()];
  let size = batch[0].file.size;
  while (upload.queue.length && batch.length < BATCH_FILES) {
    const next = upload.queue[0];
    if (next.folderId !== batch[0].folderId || size + next.file.size > BATCH_BYTES) break;
    batch.push(upload.queue.shift());
    size += next.file.size;
  }
  return { items: batch, size };
}

async function runUploads() {
  upload.running = true;
  while (upload.queue.length && !upload.cancelled && !upload.full) {
    const batch = nextBatch();
    try {
      const { results, retried } = await sendBatch(batch);
      for (const r of results) {
        if (r.error) {
          const reason = r.error.startsWith(r.filename) ? r.error.slice(r.filename.length).trim() : r.error;
          upload.problems.push({ name: r.filename, reason });
          if (r.full) upload.full = true;
        } else if (r.duplicate && !retried) {
          upload.problems.push({ name: r.filename, reason: `already in ${here()} as “${r.title}”` });
        } else {
          upload.added += 1;  // after a retry, a "duplicate" is the copy the failed attempt already saved
        }
      }
    } catch (e) {
      if (e.signedOut) return;
      const reason = upload.cancelled ? 'upload stopped' : `upload failed (${e.message}); add it again to retry`;
      batch.items.forEach(({ file }) => upload.problems.push({ name: file.name, reason }));
    }
    upload.filesDone += batch.items.length;
    upload.bytesDone += batch.size;
    upload.current = 0;
    renderUpload();
    if (upload.added && !$('#library-view').hidden) refreshArticles().catch(() => pollAgain(true, 10));
  }
  for (const { file } of upload.queue.splice(0)) {
    upload.problems.push({ name: file.name, reason: upload.full ? 'not uploaded: the storage is full' : 'upload stopped' });
  }
  upload.running = false;
  renderUpload();
  if (!upload.problems.length) upload.hideTimer = setTimeout(() => { $('#upload-panel').hidden = true; }, 6000);
  if (upload.added) {
    if (new URLSearchParams(location.search).has('q')) history.pushState({}, '', withProject('/'));
    route();
  }
}

async function sendBatch(batch) {
  for (let attempt = 0; ; attempt++) {
    try {
      const results = await postFiles(batch);
      return { results, retried: attempt > 0 };
    } catch (e) {
      if (!e.retry || upload.cancelled || attempt >= RETRY_DELAYS.length) throw e;
      upload.current = 0;
      for (let left = RETRY_DELAYS[attempt]; left > 0 && !upload.cancelled; left--) {
        upload.retryNote = `Connection problem (${e.message}). Trying again in ${left} s…`;
        renderUpload();
        await new Promise((r) => setTimeout(r, 1000));
      }
      upload.retryNote = '';
      if (upload.cancelled) throw e;
    }
  }
}

function postFiles(batch) {
  // XMLHttpRequest rather than fetch: only it reports how much of the request has been sent.
  return new Promise((resolve, reject) => {
    const fail = (message, extra = {}) => reject(Object.assign(new Error(message), extra));
    const form = new FormData();
    batch.items.forEach(({ file }) => form.append('files', file));
    if (batch.items[0].folderId !== null) form.append('folder_id', batch.items[0].folderId);
    const xhr = new XMLHttpRequest();
    upload.xhr = xhr;
    xhr.open('POST', withProject('/api/articles'));
    xhr.responseType = 'json';
    xhr.timeout = 15 * 60 * 1000;
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      upload.current = batch.size * Math.min(1, e.loaded / e.total);
      renderUpload();
    };
    xhr.onload = () => {
      if (xhr.status === 401) {  // signed out: sign in again, then come back here
        upload.running = false;
        location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
        return fail('Please sign in', { signedOut: true });
      }
      if (xhr.status >= 200 && xhr.status < 300 && Array.isArray(xhr.response)) return resolve(xhr.response);
      if (xhr.status === 413) return fail('too large for the server');
      fail(xhr.response?.detail || `server error ${xhr.status}`, { retry: xhr.status >= 500 || xhr.status === 408 || xhr.status === 429 });
    };
    xhr.onerror = () => fail('connection lost', { retry: true });
    xhr.ontimeout = () => fail('timed out', { retry: true });
    xhr.onabort = () => fail('stopped');
    xhr.onloadend = () => { if (upload.xhr === xhr) upload.xhr = null; };  // the next batch may have started already
    xhr.send(form);
  });
}

function renderUpload() {
  const panel = $('#upload-panel');
  const u = upload;
  panel.hidden = false;
  panel.classList.toggle('done', !u.running);
  panel.classList.toggle('retrying', Boolean(u.retryNote));
  const sent = u.bytesDone + u.current;
  const pct = u.bytes ? Math.round((100 * sent) / u.bytes) : 100;
  let label;
  if (u.running) {
    const files = u.files === 1 ? '1 file' : `${u.files} files`;
    label = u.cancelled ? 'Stopping…' : u.retryNote || (u.filesDone ? `Uploading: ${u.filesDone} of ${files} done` : `Uploading ${files}`);
  } else if (u.added) {
    label = `${u.added} ${u.added === 1 ? 'article' : 'articles'} added — indexing in the background`;
  } else {
    label = 'Nothing was added';
  }
  $('#upload-label').textContent = label;
  $('#upload-bytes').textContent = u.running && u.bytes ? `${mb(sent)} of ${mb(u.bytes)}` : '';
  const bar = $('#upload-bar');
  bar.hidden = !u.bytes;
  bar.setAttribute('aria-valuenow', String(pct));
  $('#upload-fill').style.width = `${u.running ? pct : 100}%`;
  $('#upload-cancel').hidden = !u.running || u.cancelled;
  $('#upload-dismiss').hidden = u.running;
  const list = $('#upload-problems');
  list.hidden = !u.problems.length;
  list.innerHTML = u.problems.length
    ? `<li class="head">Not added (${u.problems.length})</li>`
      + u.problems.map((p) => `<li><span class="name">${esc(p.name)}</span> <span class="reason">${esc(p.reason)}</span></li>`).join('')
    : '';
}

$('#upload-cancel').addEventListener('click', () => {
  upload.cancelled = true;
  upload.xhr?.abort();
  renderUpload();
});
$('#upload-dismiss').addEventListener('click', () => {
  clearTimeout(upload.hideTimer);
  $('#upload-panel').hidden = true;
});
window.addEventListener('beforeunload', (e) => {
  if (upload.running) e.preventDefault();  // leaving the page would stop the upload
});

// ---------- libraries: your own and shared projects ----------

const currentProject = () => projectList.find((p) => p.id === project);

/** This library, for messages: “Reefs” or “your library”. Plain text: in HTML, use esc(here()). */
function here() {
  return project ? `“${currentProject()?.name ?? 'this project'}”` : 'your library';
}

/** Where articles can be copied to from here: your own library and your other projects. */
function copyTargets() {
  if (!projectsOn) return [];
  return [...(project ? [{ id: null, name: 'My library' }] : []), ...projectList.filter((p) => p.id !== project)];
}

async function loadProjects(me) {
  projectsOn = Boolean(me?.projects);
  if (!projectsOn) return;
  try {
    projectList = await api('/api/projects');
  } catch (e) {
    toast(`Could not load your projects: ${e.message}`);
    return;
  }
  const current = currentProject();
  if (project && !current) { // removed from it, or it was deleted
    toast('You are no longer in that project.');
    location.replace('/');
    return;
  }
  renderSwitch();
  if (current) {
    document.title = `${current.name} · Article Library`;
    document.querySelector('.legend .l-ann').textContent = 'notes';
    $('#q').placeholder = `Search “${current.name}” — ask a question, or use "exact phrases"`;
    $('#empty').innerHTML = `<strong>No articles in “${esc(current.name)}” yet</strong>
      Drop PDF files here or use “Add PDFs”. To bring in articles from your own library, open it with the
      menu at the top, tick them (or use the copy button on a folder) and choose “Copy to…”.`;
  }
  renderList();
}

function renderSwitch() {
  const sel = $('#library-switch');
  sel.hidden = false;
  sel.innerHTML = '<option value="">My library</option>'
    + projectList.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join('')
    + '<option disabled>──────────</option>'
    + (project ? '<option value="manage">Members and settings…</option>' : '')
    + '<option value="new">New project…</option>';
  sel.value = project ? String(project) : '';
}

$('#library-switch').addEventListener('change', (e) => {
  const v = e.target.value;
  if (v === 'manage') location.href = `/projects/${project}`;
  else if (v === 'new') location.href = '/projects#new';
  else location.href = v ? `/?project=${v}` : '/';
});
window.addEventListener('pageshow', () => { if (projectsOn) renderSwitch(); }); // back from another page

let copying = null; // what the copy dialog is about: { ids, folderIds, count }
const SHOW_TITLES = 8;

/** The copy dialog says exactly what goes where, and who will see it there. */
function openCopy(what, label, articles) {
  const targets = copyTargets();
  if (!targets.length) return;
  copying = { ...what, count: articles.length };
  $('#copy-what').textContent = label;
  const titles = articles.slice(0, SHOW_TITLES).map((a) => `<li>${esc(a.title || a.filename || 'Untitled')}</li>`);
  if (articles.length > SHOW_TITLES) titles.push(`<li class="hint">and ${articles.length - SHOW_TITLES} more</li>`);
  $('#copy-titles').innerHTML = titles.join('');
  $('#copy-target').innerHTML = targets.map((t) => `<option value="${t.id ?? ''}">${esc(t.name)}</option>`).join('');
  $('#copy-notes').checked = false;
  describeCopyTarget();
  $('#copy-dialog').showModal();
}

function describeCopyTarget() {
  const to = $('#copy-target').value ? Number($('#copy-target').value) : null;
  const target = copyTargets().find((t) => t.id === to);
  const n = copying?.count ?? 0;
  const articles = `${n} article${n === 1 ? '' : 's'}`;
  $('#copy-audience').textContent = to === null
    ? 'Into your own library: only you will see the copies.'
    : `Shared: all ${target?.member_count ?? ''} members of “${target?.name ?? ''}” will see the ${articles}`
      + `${$('#copy-notes').checked ? ', and your highlights and notes on them' : ''}.`;
  $('#copy-go').textContent = `Copy ${articles} to “${target?.name ?? ''}”`;
}
$('#copy-target').addEventListener('change', describeCopyTarget);
$('#copy-notes').addEventListener('change', describeCopyTarget);

function copyFolder(id) {
  const inside = descendants(id);
  const articles = state.articles.filter((a) => a.folder_ids.some((f) => inside.has(f)));
  const n = articles.length;
  const sub = inside.size > 1 ? ' with its subfolders' : '';
  openCopy({ ids: [], folderIds: [id] }, `The folder “${pathText(id)}”${sub} and the ${n} article${n === 1 ? '' : 's'} in it:`, articles);
}

$('#copy-selected').addEventListener('click', () => {
  const articles = state.articles.filter((a) => state.selected.has(a.id));
  const n = articles.length;
  openCopy({ ids: articles.map((a) => a.id), folderIds: [] }, `${n} selected article${n === 1 ? '' : 's'}:`, articles);
});
$('#copy-cancel').addEventListener('click', () => $('#copy-dialog').close());
$('#copy-go').addEventListener('click', async () => {
  const what = copying;
  const to = $('#copy-target').value ? Number($('#copy-target').value) : null;
  const name = copyTargets().find((t) => t.id === to)?.name ?? '';
  const includeNotes = $('#copy-notes').checked;
  $('#copy-dialog').close();
  try {
    const r = await api('/api/copy', {
      method: 'POST', json: { to_project: to, ids: what.ids, folder_ids: what.folderIds, include_notes: includeNotes },
    });
    const n = (k) => `${k} article${k === 1 ? '' : 's'}`;
    const parts = [`Copied ${n(r.copied)} to “${name}”`];
    if (r.already) parts.push(`${n(r.already)} ${r.already === 1 ? 'was' : 'were'} there already`);
    if (r.skipped.length) parts.push(`not copied: ${r.skipped.map((x) => `“${x.title}” (${x.reason})`).join(', ')}`);
    toast(`${parts.join('; ')}.`, 9000);
    state.selected.clear();
    renderList();
  } catch (e) {
    toast(`Could not copy: ${e.message}`, 6000);
  }
});

// ---------- wiring ----------

$('#search-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const q = $('#q').value.trim();
  history.pushState({}, '', withProject(q ? `/?q=${encodeURIComponent(q)}` : '/'));
  route();
});
$('#back-to-library').addEventListener('click', (e) => {
  e.preventDefault();
  history.pushState({}, '', withProject('/'));
  route();
});
$('#filter').addEventListener('input', (e) => { state.filter = e.target.value; renderList(); });
$('#dup-notice').addEventListener('click', (e) => {
  const a = e.target.closest('[data-dupes]');
  if (!a) return;
  e.preventDefault();
  state.onlyDupes = a.dataset.dupes === 'on';
  renderList();
});
$('#tag-filter').addEventListener('change', (e) => { state.tag = e.target.value; renderList(); });
$('#with-sub').addEventListener('change', (e) => {
  state.withSub = e.target.checked;
  store('with-subfolders', state.withSub);
  renderList();
});
$('#folder-title').addEventListener('click', (e) => {
  const crumb = e.target.closest('[data-open]');
  if (crumb) selectFolder(Number(crumb.dataset.open));
});
$('#select-all').addEventListener('change', (e) => {
  state.selected = new Set(e.target.checked ? visibleArticles().map((a) => a.id) : []);
  renderList();
});
$('#clear-selection').addEventListener('click', () => { state.selected.clear(); renderList(); });
async function folderChoice(select, action) {
  const choice = select.value;
  select.value = '';
  if (!choice) return;
  const ids = [...state.selected];
  let folderId = choice === 'none' ? null : Number(choice);
  if (choice === 'new') {
    const name = prompt(`Name of the new folder for the ${ids.length} selected article${ids.length > 1 ? 's' : ''}:`)?.trim();
    if (!name) return;
    try {
      const parent = typeof state.folder === 'number' ? state.folder : null;
      folderId = (await api('/api/folders', { method: 'POST', json: { name, parent_id: parent } })).id;
      if (parent !== null) state.expanded.add(parent);
      await loadFolders();
    } catch (err) {
      toast(err.message, 5000);
      return;
    }
  }
  fileArticles(ids, action, folderId);
}
$('#move-to').addEventListener('change', (e) => folderChoice(e.target, 'move'));
$('#add-to').addEventListener('change', (e) => folderChoice(e.target, 'add'));
$('#remove-from').addEventListener('click', () => fileArticles([...state.selected], 'remove'));

$('#new-folder').addEventListener('click', () => startFolderEdit({ mode: 'new', parent: null }));
$('#folder-toggle').addEventListener('click', () => setFolderPane(!$('#folder-pane').classList.contains('open')));
$('#folder-tree').addEventListener('click', (e) => {
  const toggle = e.target.closest('[data-toggle]');
  const open = e.target.closest('[data-open]');
  const act = e.target.closest('[data-act]');
  if (toggle) {
    const id = Number(toggle.dataset.toggle);
    if (!state.expanded.delete(id)) state.expanded.add(id);
    store(OPEN_KEY, [...state.expanded]);
    renderFolders();
  } else if (act) {
    const id = Number(act.closest('.folder-item').dataset.folder);
    if (act.dataset.act === 'new') startFolderEdit({ mode: 'new', parent: id });
    else if (act.dataset.act === 'rename') startFolderEdit({ mode: 'rename', id });
    else if (act.dataset.act === 'copy') copyFolder(id);
    else deleteFolder(id);
  } else if (open) {
    const key = open.dataset.open;
    selectFolder(/^\d+$/.test(key) ? Number(key) : key);
  }
});
$('#folder-tree').addEventListener('keydown', (e) => {
  const input = e.target.closest('.folder-input');
  if (!input) return;
  if (e.key === 'Enter') {
    e.preventDefault();
    commitFolderEdit(input.value);
  } else if (e.key === 'Escape') {
    state.folderEditing = null;
    renderFolders();
  }
});
$('#folder-tree').addEventListener('focusout', (e) => {
  const input = e.target.closest('.folder-input');
  if (!input || !state.folderEditing) return;
  const value = input.value;
  setTimeout(() => { // a click elsewhere in the tree lands first
    if (document.activeElement?.classList.contains('folder-input')) return;
    commitFolderEdit(value);
  }, 120);
});

// Drag articles onto a folder to move them there (with Alt/Option held: to add them, keeping their
// other folders); drag a folder onto another to nest it.
$('#article-list').addEventListener('dragstart', (e) => {
  const row = e.target.closest?.('.article-row');
  if (!row || e.target.closest('.tags')) return;
  const id = Number(row.dataset.id);
  const ids = state.selected.has(id) ? [...state.selected] : [id];
  e.dataTransfer.setData(ART_TYPE, JSON.stringify(ids));
  e.dataTransfer.effectAllowed = 'all';
  const ghost = document.createElement('div');
  ghost.className = 'drag-ghost';
  ghost.textContent = ids.length > 1 ? `${ids.length} articles` : row.querySelector('.article-title').textContent;
  document.body.appendChild(ghost);
  e.dataTransfer.setDragImage(ghost, 12, 12);
  setTimeout(() => ghost.remove());
});
$('#folder-tree').addEventListener('dragstart', (e) => {
  const item = e.target.closest?.('.folder-item[draggable="true"]');
  if (!item) return;
  draggingFolder = Number(item.dataset.folder);
  e.dataTransfer.setData(FOLDER_TYPE, String(draggingFolder));
  e.dataTransfer.effectAllowed = 'move';
});

function dropAllowed(e, item) {
  const target = item?.dataset.folder;
  if (!target) return false;
  const types = [...e.dataTransfer.types];
  if (types.includes(ART_TYPE)) return target !== 'all';
  if (types.includes(FOLDER_TYPE) && draggingFolder !== null) {
    if (target === 'all') return folderById(draggingFolder)?.parent_id !== null;
    return target !== 'unfiled' && !descendants(draggingFolder).has(Number(target))
      && folderById(draggingFolder)?.parent_id !== Number(target);
  }
  return false;
}

const clearDropTargets = () => document.querySelectorAll('.drop-target').forEach((el) => el.classList.remove('drop-target', 'drop-add'));
$('#folder-tree').addEventListener('dragover', (e) => {
  const item = e.target.closest('.folder-item');
  if (!dropAllowed(e, item)) {
    if (!e.dataTransfer.types.includes('Files')) e.dataTransfer.dropEffect = 'none'; // PDFs may land anywhere
    return;
  }
  e.preventDefault();
  e.stopPropagation();
  const adding = e.altKey && e.dataTransfer.types.includes(ART_TYPE) && item.dataset.folder !== 'unfiled';
  e.dataTransfer.dropEffect = adding ? 'copy' : 'move';
  item.classList.toggle('drop-add', adding);
  if (!item.classList.contains('drop-target')) {
    clearDropTargets();
    item.classList.add('drop-target');
  }
});
$('#folder-tree').addEventListener('dragleave', (e) => {
  const item = e.target.closest('.folder-item');
  if (item && !item.contains(e.relatedTarget)) item.classList.remove('drop-target', 'drop-add');
});
$('#folder-tree').addEventListener('drop', (e) => {
  const item = e.target.closest('.folder-item');
  clearDropTargets();
  if (!dropAllowed(e, item)) return;
  e.preventDefault();
  const target = item.dataset.folder;
  const articles = e.dataTransfer.getData(ART_TYPE);
  if (articles) {
    const adding = e.altKey && target !== 'unfiled';
    fileArticles(JSON.parse(articles), adding ? 'add' : 'move', target === 'unfiled' ? null : Number(target));
  } else if (draggingFolder !== null) {
    moveFolder(draggingFolder, target === 'all' ? null : Number(target));
  }
});
document.addEventListener('dragend', () => { draggingFolder = null; clearDropTargets(); });
$('#sort').addEventListener('change', (e) => { state.sort = e.target.value; renderList(); });
$('#file-input').addEventListener('change', (e) => { uploadFiles(e.target.files); e.target.value = ''; });
window.addEventListener('popstate', route);

let dragDepth = 0;
// A link dragged in from another tab or the address bar (not an article or folder of this page).
const isOwnDrag = (types) => types.includes(ART_TYPE) || types.includes(FOLDER_TYPE);
const droppedLink = (types) => webPages && types.includes('text/uri-list') && !isOwnDrag(types);
window.addEventListener('dragenter', (e) => {
  const types = [...(e.dataTransfer?.types || [])];
  const files = types.includes('Files');
  if (!files && !droppedLink(types)) return;
  dragDepth++;
  $('#drop-overlay').textContent = files ? `Drop PDFs to add them to ${here()}` : 'Drop the link to save this web page';
  $('#drop-overlay').hidden = false;
});
window.addEventListener('dragleave', () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) $('#drop-overlay').hidden = true;
});
window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => {
  e.preventDefault();
  dragDepth = 0;
  $('#drop-overlay').hidden = true;
  if (e.dataTransfer?.files?.length) {
    uploadFiles(e.dataTransfer.files);
  } else if (droppedLink([...(e.dataTransfer?.types || [])])) {
    const url = e.dataTransfer.getData('text/uri-list').split(/\r?\n/).find((l) => l && !l.startsWith('#'));
    if (url && /^https?:\/\//.test(url) && !url.startsWith(location.origin)) saveWebPage(url.trim());
  }
});

async function saveWebPage(url) {
  try {
    await api('/api/web', { method: 'POST', json: { url, folder_id: typeof state.folder === 'number' ? state.folder : null } });
    toast('Saving the page. It shows up in the list, and can be opened once it is ready.');
    loadArticles();
    return true;
  } catch (err) {
    toast(`Could not save the page: ${err.message}`, 8000);
    return false;
  }
}

$('#add-web').addEventListener('click', () => {
  $('#web-form').hidden = !$('#web-form').hidden;
  if (!$('#web-form').hidden) $('#web-url').focus();
});
$('#web-cancel').addEventListener('click', () => { $('#web-form').hidden = true; });
$('#web-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (await saveWebPage($('#web-url').value.trim())) {
    $('#web-url').value = '';
    $('#web-form').hidden = true;
  }
});

$('#filter').value = state.filter;
$('#sort').value = state.sort;
document.querySelector('.brand').href = withProject('/'); // home is this library's list
$('#back-to-library').href = withProject('/');
$('#history-link').href = withProject('/history');
$('#trash-link').href = withProject('/trash');
route();
ollamaStatus($('#status'));
themeButton($('#theme-toggle'));
accountLink($('#account-link')).then((me) => {
  webPages = Boolean(me?.web_pages);
  $('#add-web').hidden = !webPages;
  loadProjects(me);
});
