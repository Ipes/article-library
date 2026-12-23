"""The History page (every change to a library, by people and by Claude, with Undo) and the Trash page
(deleted articles, with Restore), for one's own library or a project (?project=<id>)."""

import math
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from . import db, journal, trash
from .webauth import CurrentUser, _error, _page

router = APIRouter()

# Shows times in the reader's own time zone (they are stored in UTC).
LOCAL_TIMES = """<script>
for (const t of document.querySelectorAll('time[datetime]')) {
  const d = new Date(t.getAttribute('datetime'));
  if (!isNaN(d)) t.textContent = d.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}
</script>"""


def _open(user, project: int | None):
    from .server import open_library  # the same membership check as every other request

    return open_library(user, project)


def _q(project: int | None, **extra) -> str:
    params = {k: v for k, v in {"project": project, **extra}.items() if v not in (None, "", False)}
    return ("?" + urlencode(params)) if params else ""


def _library_name(user, access) -> str:
    if access.project_id is None:
        return "Your library"
    from . import accounts, projects

    conn = accounts.connect()
    try:
        return projects.get(conn, user["id"], access.project_id)["name"]
    finally:
        conn.close()


def _nav(project: int | None, here: str) -> str:
    back = f"/{_q(project)}"
    other = ("Trash", "/trash") if here == "history" else ("History", "/history")
    return (f'<a class="btn" href="{back}">← Library</a>'
            f'<a class="btn" href="{other[1]}{_q(project)}">{other[0]}</a>')


def _notice(text: str) -> str:
    return f'<div class="notice ok" role="status">{escape(text)}</div>' if text else ""


def _history_page(user, project: int | None, only_claude: bool = False, done: str = "", error: str = "",
                  force_step: str = "", status: int = 200) -> HTMLResponse:
    access = _open(user, project)
    conn = db.connect(access.library)
    try:
        steps = journal.steps(conn, 100, "claude" if only_claude else None)
    finally:
        conn.close()
    name = _library_name(user, access)
    rows = []
    for s in steps:
        who = f"for {s['actor']}" if s["via"] == "claude" else (s["actor"] or "the system")
        badge = '<span class="pill">Claude</span> ' if s["via"] == "claude" else ""
        changes = "".join(f"<li>{escape(c)}</li>" for c in s["changes"]) or "<li class='hint'>(nothing left to show)</li>"
        if s["undone_by"]:
            action = '<span class="pill off">Undone</span>'
        elif not s["changes"]:
            action = ""
        else:
            force = s["id"] == force_step
            action = f"""<form method="post" action="/history/{s['id']}/undo{_q(project)}">
                {'<input type="hidden" name="force" value="1">' if force else ''}
                <button class="btn small{' danger' if force else ''}">{'Undo anyway' if force else 'Undo'}</button></form>"""
        undo_note = '<span class="hint"> · an undo</span>' if s["undoes"] else ""
        rows.append(f"""<li class="history-step"><div class="history-head">
            <span>{badge}<b>{escape(who)}</b> · <time datetime="{escape(s['at'])}">{escape(s['at'][:16])}</time>{undo_note}</span>
            {action}</div><ul class="history-changes">{changes}</ul></li>""")
    toggle = (f'<a href="/history{_q(project)}">Show all changes</a>' if only_claude
              else f'<a href="/history{_q(project, claude=1)}">Show only Claude\'s changes</a>')
    return _page("History", f"""
    <div class="row"><h1>History</h1><span class="spacer"></span>{_nav(project, 'history')}</div>
    <p class="hint">{escape(name)}: every change of the last {journal.KEEP_DAYS} days, by people and by Claude.
      Undo puts things back as they were; an undo shows up here too, so it can be undone in turn. {toggle}</p>
    {_notice(done)}{_error(error)}
    <ul class="history">{''.join(rows) or '<li class="hint">No changes yet.</li>'}</ul>
    {LOCAL_TIMES}""", status=status, wide=True)


@router.get("/history")
def history_page(user: CurrentUser, project: int | None = None, claude: int = 0, done: str = ""):
    return _history_page(user, project, bool(claude), done=done)


@router.post("/history/{step_id}/undo")
def undo(step_id: str, user: CurrentUser, project: int | None = None, force: Annotated[str, Form()] = ""):
    from .server import worker

    access = _open(user, project)
    conn = db.connect(access.library)
    try:
        try:
            result = journal.undo(conn, step_id, force=bool(force), member=access.member,
                                  owner=access.role == "owner")
        except journal.UndoError as e:
            msg = str(e)
            conflict = "changed again since" in msg or "written again" in msg
            return _history_page(user, project, error=msg, force_step=step_id if conflict else "", status=409)
        what = journal.describe(conn, step_id, max_lines=2)
    finally:
        conn.close()
    worker.submit(access.library, None)
    done = "Undone: " + "; ".join(what)
    if result["missing"]:
        done += ". Couldn't bring back: " + "; ".join(result["missing"])
    return RedirectResponse(f"/history{_q(project, done=done)}", 303)


def _trash_page(user, project: int | None, done: str = "", error: str = "", status: int = 200) -> HTMLResponse:
    access = _open(user, project)
    items = trash.items(access.library)
    name = _library_name(user, access)
    rows = []
    for t in items:
        when = datetime.fromisoformat(t["trashed_at"]) if t["trashed_at"] else datetime.now(UTC)
        seconds = (when + timedelta(days=trash.KEEP_DAYS) - datetime.now(UTC)).total_seconds()
        left = max(0, math.ceil(seconds / 86400))
        authors = ", ".join(t["authors"][:3]) + (" et al." if len(t["authors"]) > 3 else "")
        meta = " · ".join(x for x in (authors, str(t["year"] or "")) if x)
        rows.append(f"""<li><span><b>{escape(t['title'] or t['filename'] or 'Untitled')}</b>
            <span class="hint">{escape(meta)}<br>deleted <time datetime="{escape(t['trashed_at'] or '')}">{escape((t['trashed_at'] or '')[:10])}</time>
            by {escape(t['trashed_by'] or 'someone')} · removed for good in {left} day{'s' if left != 1 else ''}</span></span>
            <span class="row">
              <form method="post" action="/trash/{t['id']}/restore{_q(project)}"><button class="btn small primary">Restore</button></form>
              {f"""<form method="post" action="/trash/{t['id']}/delete{_q(project)}" onsubmit="return confirm(this.dataset.ask)"
                data-ask="Remove “{escape(t['title'] or 'this article')}” for good? This can't be undone.">
                <button class="btn small danger">Delete for good</button></form>""" if access.may_purge(t["trashed_by"]) else ""}
            </span></li>""")
    empty = f"""<form method="post" action="/trash/empty{_q(project)}" onsubmit="return confirm(this.dataset.ask)"
        data-ask="Remove all {len(items)} articles in the trash for good? This can't be undone.">
        <button class="btn danger">Empty the trash</button></form>""" if items and access.may_purge(None) else ""
    if project is not None and items and not access.may_purge(None):
        empty = ('<p class="hint">Only an owner of the project, or whoever deleted an article, can remove it for '
                 'good before then.</p>')
    return _page("Trash", f"""
    <div class="row"><h1>Trash</h1><span class="spacer"></span>{_nav(project, 'trash')}</div>
    <p class="hint">{escape(name)}: deleted articles stay here {trash.KEEP_DAYS} days, then they are removed for good.
      Restoring brings an article back with its highlights, notes and folders.</p>
    {_notice(done)}{_error(error)}
    <ul class="apps trash">{''.join(rows) or '<li class="hint">The trash is empty.</li>'}</ul>
    {empty}{LOCAL_TIMES}""", status=status, wide=True)


@router.get("/trash")
def trash_page(user: CurrentUser, project: int | None = None, done: str = ""):
    return _trash_page(user, project, done=done)


@router.post("/trash/{trash_id}/restore")
def restore(trash_id: int, user: CurrentUser, project: int | None = None):
    from .server import worker

    access = _open(user, project)
    conn = db.connect(access.library)
    try:
        try:
            r = trash.restore(conn, trash_id)
        except KeyError:
            return _trash_page(user, project, error="That article is no longer in the trash.", status=404)
    finally:
        conn.close()
    worker.submit(access.library, None)
    done = f"Restored “{r['title']}”."
    return RedirectResponse(f"/trash{_q(project, done=done)}", 303)


@router.post("/trash/{trash_id}/delete")
def delete_for_good(trash_id: int, user: CurrentUser, project: int | None = None):
    access = _open(user, project)
    item = next((t for t in trash.items(access.library) if t["id"] == trash_id), None)
    if item is None:
        return _trash_page(user, project, error="That article is no longer in the trash.", status=404)
    if not access.may_purge(item["trashed_by"]):
        return _trash_page(user, project, status=403,
                           error="Only an owner of the project, or whoever deleted it, can remove it for good.")
    trash.purge(access.library, trash_id=trash_id)
    return RedirectResponse(f"/trash{_q(project, done='Removed for good.')}", 303)


@router.post("/trash/empty")
def empty(user: CurrentUser, project: int | None = None):
    access = _open(user, project)
    if not access.may_purge(None):
        return _trash_page(user, project, error="Only an owner of the project can empty its trash.", status=403)
    n = trash.purge(access.library, days=0)
    done = f"Removed {n} article{'s' if n != 1 else ''} for good."
    return RedirectResponse(f"/trash{_q(project, done=done)}", 303)
