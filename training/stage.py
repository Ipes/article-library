"""The browser the videos are recorded in: the demo server on a fresh copy of the demo library, and a
Chromium that looks like a phone (or a laptop) and is signed in as one of the demo people.

The pages are opened under the team's public address (demo_library.PUBLIC_URL), so addresses, the
connector address and the Shortcut look as they will for colleagues. Every request to that address is
answered by the local demo server instead (`_to_demo`); nothing reaches the real one.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import Browser, BrowserContext, Page, Route, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from demo_library import LIVE, LOCAL, PUBLIC_URL

PHONE = {"viewport": {"width": 390, "height": 720}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True,
         "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
                       "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"}
LAPTOP = {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 2}
DEVICES = {"phone": PHONE, "laptop": LAPTOP}


class DemoServer:
    """`uv run python training/demo_library.py serve` for as long as the `with` block lasts."""

    def __enter__(self):
        self.proc = subprocess.Popen(["uv", "run", "--quiet", "python", str(HERE / "demo_library.py"), "serve", "--quiet"],
                                     cwd=REPO, stdout=subprocess.PIPE, text=True, start_new_session=True)
        for line in self.proc.stdout:
            if line.startswith("ready"):
                break
        else:
            raise RuntimeError("the demo server did not start; build the demo library first")
        self.sessions = json.loads((LIVE / "sessions.json").read_text())
        return self

    def __exit__(self, *exc):
        os.killpg(self.proc.pid, signal.SIGTERM)  # uv, the serve script and the server it started
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)


class Stage:
    """Playwright with one browser context per (person, device)."""

    def __init__(self, server: DemoServer, headless: bool = True):
        self.server = server
        self.http = httpx.Client(base_url=LOCAL, timeout=120)
        self.pw = sync_playwright().start()
        self.browser: Browser = self.pw.chromium.launch(headless=headless)
        self.contexts: dict[tuple[str, str], BrowserContext] = {}

    def close(self):
        for ctx in self.contexts.values():
            ctx.close()
        self.browser.close()
        self.pw.stop()

    def page(self, user: str, device: str = "phone", theme: str = "light") -> Page:
        key = (user, device)
        if key not in self.contexts:
            ctx = self.browser.new_context(**DEVICES[device], color_scheme=theme, locale="en-US",
                                           timezone_id="Europe/Brussels")
            if user:
                ctx.add_cookies([{"name": "articledb_session", "value": self.server.sessions[user],
                                  "url": PUBLIC_URL, "secure": True, "httpOnly": True, "sameSite": "Lax"}])
            ctx.route(f"{PUBLIC_URL}/**", self._to_demo)
            ctx.add_init_script(_QUIET_SCROLLBARS)
            self.contexts[key] = ctx
        ctx = self.contexts[key]
        return ctx.pages[0] if ctx.pages else ctx.new_page()

    def _to_demo(self, route: Route):
        req = route.request
        path = req.url[len(PUBLIC_URL):] or "/"
        headers = {k: v for k, v in req.all_headers().items() if k.lower() not in ("host", "content-length")}
        try:
            r = self.http.request(req.method, path, headers=headers, content=req.post_data_buffer)
            # After a form post, follow the app's redirect here: Chromium drops the cookie when it follows a
            # redirect that an intercepted request was answered with.
            location = r.headers.get("location", "")
            if req.method == "POST" and r.is_redirect and location.startswith(("/", PUBLIC_URL)):
                keep = {k: v for k, v in headers.items() if k.lower() not in ("content-type", "origin")}
                r = self.http.get(location.removeprefix(PUBLIC_URL),
                                  headers=keep)
        except httpx.HTTPError as e:
            route.abort()
            print(f"demo server: {req.method} {path} failed: {e}", file=sys.stderr)
            return
        out = [(k, v) for k, v in r.headers.multi_items() if k.lower() not in ("content-encoding", "content-length",
                                                                                 "transfer-encoding")]
        route.fulfill(status=r.status_code, headers=dict(_merge(out)), body=r.content)


def _merge(items):
    """Headers for route.fulfill: repeated ones (Set-Cookie) joined by newlines, as Playwright expects."""
    merged: dict[str, str] = {}
    for k, v in items:
        merged[k] = f"{merged[k]}\n{v}" if k in merged else v
    return merged.items()


# Overlay scrollbars like a phone's, so laptop screenshots don't show grey bars either.
_QUIET_SCROLLBARS = """
addEventListener('DOMContentLoaded', () => {
  const s = document.createElement('style');
  s.textContent = '::-webkit-scrollbar{width:0;height:0}';
  document.head.appendChild(s);
});
"""


def wait_quiet(page: Page, ms: int = 400) -> None:
    """Until the page has finished loading what it asked for, plus a moment for it to settle."""
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PlaywrightTimeout:
        pass  # a page that keeps polling is never idle; it has loaded by now
    page.wait_for_timeout(ms)


if __name__ == "__main__":  # quick look: screenshots of a few pages into training/.cache/look/
    out = HERE / ".cache" / "look"
    out.mkdir(parents=True, exist_ok=True)
    with DemoServer() as server:
        stage = Stage(server)
        try:
            for i, path in enumerate(sys.argv[1:] or ["/"]):
                user, _, path = path.rpartition(":") if ":" in path and not path.startswith("/") else ("alex", "", path)
                device = "laptop" if user.endswith("@laptop") else "phone"
                page = stage.page(user.removesuffix("@laptop") or "alex", device)
                page.goto(PUBLIC_URL + path)
                wait_quiet(page, 1200)
                page.screenshot(path=out / f"{i:02d}.png", full_page="--full" in sys.argv)
                print(out / f"{i:02d}.png", path)
                time.sleep(0.1)
        finally:
            stage.close()
