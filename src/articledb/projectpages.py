"""The pages for shared projects: your projects and a new one (/projects), and one project's members
and settings (/projects/<id>). Plain forms, like the account and admin pages."""

from html import escape
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from . import accounts, libraries, projects
from .webauth import CurrentUser, _date, _error, _page

router = APIRouter()


def _enabled(user) -> None:
    if not projects.enabled_for(user["username"]):
        raise HTTPException(404, "Not found")


def _notice(message: str) -> str:
    return f'<div class="notice ok" role="status">{escape(message)}</div>' if message else ""


def _list_page(user, error: str = "", status: int = 200) -> HTMLResponse:
    conn = accounts.connect()
    try:
        mine = projects.for_user(conn, user["id"])
    finally:
        conn.close()
    rows = "".join(
        f"""<li><span><a href="/?project={p['id']}"><b>{escape(p['name'])}</b></a>
          <span class="hint">· {'owner' if p['role'] == 'owner' else 'member'} · {p['member_count']}
          {'person' if p['member_count'] == 1 else 'people'} ·
          {libraries.library_usage(projects.library_dir(p['id']))['articles']} articles</span></span>
          <a class="btn small" href="/projects/{p['id']}">Members and settings</a></li>"""
        for p in mine
    ) or '<li class="hint">You are not in any projects yet.</li>'
    return _page("Shared projects", f"""
    <div class="row"><h1>Shared projects</h1><span class="spacer"></span><a class="btn" href="/">← My library</a></div>
    <p class="hint">A project is a library you share with colleagues. Everyone in it sees its articles, and each
      other's highlights and notes. Your own library stays private: copy articles into a project from it.</p>
    <ul class="apps">{rows}</ul>
    <h2 id="new">New project</h2>
    {_error(error)}
    <form method="post" action="/projects" class="row">
      <input class="input" name="name" placeholder="Name, e.g. Coral reef review" maxlength="{projects.MAX_NAME}" required>
      <button class="btn primary">Create project</button>
    </form>""", status=status, wide=True)


@router.get("/projects")
def projects_page(user: CurrentUser):
    _enabled(user)
    return _list_page(user)


@router.post("/projects")
def create_project(user: CurrentUser, name: Annotated[str, Form()] = ""):
    _enabled(user)
    conn = accounts.connect()
    try:
        project_id = projects.create(conn, user["id"], name)
    except accounts.AccountError as e:
        return _list_page(user, error=str(e), status=400)
    finally:
        conn.close()
    return RedirectResponse(f"/projects/{project_id}?created=1", 303)


def _project_page(user, project_id: int, message: str = "", error: str = "", status: int = 200) -> HTMLResponse:
    conn = accounts.connect()
    try:
        try:
            project = projects.get(conn, user["id"], project_id)
            members = projects.members(conn, user["id"], project_id)
        except projects.NotFound:
            raise HTTPException(404, "Project not found") from None
    finally:
        conn.close()
    owner = project["role"] == "owner"
    base = f"/projects/{project_id}"
    rows = []
    for m in members:
        you = m["user_id"] == user["id"]
        actions = []
        if owner and not you:
            other = "member" if m["role"] == "owner" else "owner"
            actions.append(f"""<form method="post" action="{base}/members/{m['user_id']}/role">
                <input type="hidden" name="role" value="{other}">
                <button class="btn small">Make {other}</button></form>""")
            actions.append(f"""<form method="post" action="{base}/members/{m['user_id']}/remove"
                onsubmit="return confirm(this.dataset.ask)"
                data-ask="Remove {escape(m['username'])} from this project? What they added stays.">
                <button class="btn small danger">Remove</button></form>""")
        if you:
            actions.append(f"""<form method="post" action="{base}/members/{m['user_id']}/remove"
                onsubmit="return confirm(this.dataset.ask)"
                data-ask="Leave this project? You can only come back if an owner adds you again.">
                <button class="btn small danger">Leave</button></form>""")
        state = ' <span class="pill off">Disabled</span>' if m["disabled"] else ""
        rows.append(f"""<tr><td><b>{escape(m['username'])}</b>{' <span class="hint">(you)</span>' if you else ''}{state}</td>
            <td>{'Owner' if m['role'] == 'owner' else 'Member'}</td><td>{_date(m['added_at'])}</td>
            <td class="actions">{''.join(actions)}</td></tr>""")
    owner_forms = ""
    if owner:
        owner_forms = f"""
    <h2>Add someone</h2>
    <p class="hint">They need an account on this library already; an administrator makes accounts.</p>
    <form method="post" action="{base}/members" class="row add-user">
      <input class="input" name="username" placeholder="Their user name" autocapitalize="none" required>
      <label class="check"><input type="checkbox" name="role" value="owner"> Owner</label>
      <button class="btn primary">Add to project</button>
    </form>
    <h2>Name</h2>
    <form method="post" action="{base}/rename" class="row">
      <input class="input" name="name" value="{escape(project['name'])}" maxlength="{projects.MAX_NAME}" required>
      <button class="btn">Rename</button>
    </form>
    <h2>Delete the project</h2>
    <p class="hint">Deletes its articles, highlights and notes for everyone. Copies in people's own libraries stay.</p>
    <form method="post" action="{base}/delete" onsubmit="return confirm(this.dataset.ask)"
      data-ask="Delete “{escape(project['name'])}” with all its articles, highlights and notes, for everyone? This cannot be undone.">
      <button class="btn danger">Delete project</button>
    </form>"""
    return _page(project["name"], f"""
    <div class="row"><h1>{escape(project['name'])}</h1><span class="spacer"></span>
      <a class="btn primary" href="/?project={project_id}">Open project</a>
      <a class="btn" href="/projects">All projects</a></div>
    {_notice(message)}{_error(error)}
    <p class="hint">Owners manage the members and the project, and can remove any article. Members add, organise,
      highlight and annotate, and remove what they added. Everyone sees everyone's highlights and notes.</p>
    <h2>People</h2>
    <div class="table-wrap"><table class="users">
      <thead><tr><th>Name</th><th>Role</th><th>Added</th><th></th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table></div>
    {owner_forms}""", status=status, wide=True)


@router.get("/projects/{project_id}")
def project_page(project_id: int, user: CurrentUser, created: int = 0):
    _enabled(user)
    message = "Project created. Add the people you work with, then copy articles into it." if created else ""
    return _project_page(user, project_id, message=message)


def _act(user, project_id: int, fn, *args, done: str = ""):
    """Runs a projects.* change and shows the project page again, with what happened."""
    _enabled(user)
    conn = accounts.connect()
    try:
        fn(conn, user["id"], project_id, *args)
    except projects.NotFound:
        raise HTTPException(404, "Project not found") from None
    except (projects.NotAllowed, accounts.AccountError) as e:
        return _project_page(user, project_id, error=str(e), status=400)
    finally:
        conn.close()
    return _project_page(user, project_id, message=done)


@router.post("/projects/{project_id}/members")
def add_member(project_id: int, user: CurrentUser, username: Annotated[str, Form()] = "",
               role: Annotated[str, Form()] = "member"):
    return _act(user, project_id, projects.add_member, username, "owner" if role == "owner" else "member",
                done=f"Added {username.strip().lower()}. They see the project in the menu at the top of their library.")


@router.post("/projects/{project_id}/members/{member_id}/role")
def change_role(project_id: int, member_id: int, user: CurrentUser, role: Annotated[str, Form()] = "member"):
    return _act(user, project_id, projects.set_role, member_id, role, done="Role changed.")


@router.post("/projects/{project_id}/members/{member_id}/remove")
def remove_member(project_id: int, member_id: int, user: CurrentUser):
    if member_id != user["id"]:
        return _act(user, project_id, projects.remove_member, member_id, done="Removed.")
    _enabled(user)  # leaving: afterwards the project page is no longer theirs to see
    conn = accounts.connect()
    try:
        projects.remove_member(conn, user["id"], project_id, member_id)
    except projects.NotFound:
        raise HTTPException(404, "Project not found") from None
    except accounts.AccountError as e:
        return _project_page(user, project_id, error=str(e), status=400)
    finally:
        conn.close()
    return RedirectResponse("/projects", 303)


@router.post("/projects/{project_id}/rename")
def rename(project_id: int, user: CurrentUser, name: Annotated[str, Form()] = ""):
    return _act(user, project_id, projects.rename, name, done="Renamed.")


@router.post("/projects/{project_id}/delete")
def delete(project_id: int, user: CurrentUser):
    from .server import worker

    _enabled(user)
    conn = accounts.connect()
    try:
        projects.delete(conn, user["id"], project_id)
    except projects.NotFound:
        raise HTTPException(404, "Project not found") from None
    except projects.NotAllowed as e:
        return _project_page(user, project_id, error=str(e), status=400)
    finally:
        conn.close()
    worker.forget(projects.library_dir(project_id))
    return RedirectResponse("/projects", 303)
