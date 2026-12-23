"""Takes the README's screenshots (docs/images/) in the demo library, so they show made-up people only:

    uv run --with playwright python training/screenshots.py

Build the demo library first (see README.md in this folder). Ollama must be running. The article shown
opened is Wei et al., Chain-of-Thought Prompting (arXiv 2201.11903), which is licensed CC BY 4.0.
CHROMIUM can name the browser to use, when Playwright's own isn't installed.
"""

import os
import sys
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from demo_library import COLLEAGUE, LOCAL, ME, Web, fresh_copy, highlight, session_cookie, start_server
from playwright.sync_api import sync_playwright

OUT = HERE.parent / "docs" / "images"
QUESTION = "how can I cheaply customise a large model?"
READING = "does it help to solve a problem step by step?"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    data = fresh_copy()
    server = start_server(data)
    try:
        me = Web(data, ME)
        cot = next(a["id"] for a in me("GET", "/api/articles") if a["title"].startswith("Chain-of-Thought"))
        highlight(me, data / "users" / ME, cot,
                  "It is typical to decompose the problem into intermediate steps and solve each before giving the final answer",
                  "Good everyday example for the introduction.")
        project = me("GET", "/api/projects")[0]["id"]
        me("PATCH", f"/api/articles/{cot}", json={
            "notes": "Start with the grade-school maths example: everyone gets it.\nCheck which model sizes this works for."})
        me("POST", "/api/copy", json={"to_project": project, "ids": [cot], "include_notes": True})
        maya, shared = Web(data, COLLEAGUE), data / "projects" / str(project)
        ours = next(a["id"] for a in maya("GET", "/api/articles", params={"project": project})
                    if a["title"].startswith("Chain-of-Thought"))
        highlight(maya, shared, ours, "We will show that sufficiently large",
                  "So not for the small model we run on phones.", project=project)
        maya("PATCH", f"/api/articles/{ours}", params={"project": project}, json={
            "notes": "Section 2 has the clearest explanation. I'll try it on our own questions this week."})
        theirs = maya("GET", f"/api/articles/{ours}", params={"project": project})["annotations"]
        hit = next(m for r in me("GET", f"/api/search?q={quote(READING)}")["results"] if r["article"]["id"] == cot
                   for m in r["matches"] if m["kind"] == "text")
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM"))

            def shot(name: str, path: str, user: str = ME, size=(1280, 800), wait: int = 1500, act=None) -> None:
                context = browser.new_context(viewport={"width": size[0], "height": size[1]}, device_scale_factor=2)
                context.add_cookies([{"name": "articledb_session", "value": session_cookie(data, user), "url": LOCAL}])
                page = context.new_page()
                page.goto(LOCAL + path)
                page.wait_for_load_state("networkidle")
                if act:
                    act(page)
                page.wait_for_timeout(wait)
                page.screenshot(path=OUT / f"{name}.png")
                context.close()

            shot("library", "/", size=(1360, 800))
            shot("search", f"/?q={quote(QUESTION)}", wait=2500)
            shot("reader", f"/article/{cot}?q={quote(READING)}&at={hit['chunk_id']}", size=(1280, 860), wait=5000)
            shot("project", f"/article/{ours}?project={project}&ann={theirs[-1]['id']}&tab=notes", user=COLLEAGUE,
                 size=(1280, 860), wait=5000)
            shot("phone", f"/?q={quote(QUESTION)}", size=(390, 780), wait=2500)
            browser.close()
    finally:
        server.terminate()
        server.wait(30)


if __name__ == "__main__":
    main()
