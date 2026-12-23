"""Recording a video as a "take": the script drives the browser, and every visible change becomes a
screenshot placed on a timeline next to the narration. Nothing is captured in real time, so a slow page
never shows up as a slow video, and the pace is set here:

- each `say(...)` starts a beat: one sentence of narration, with the actions that go with it;
- actions inside a beat take a fixed amount of video time (a tap 0.8 s, typing 13 characters a second),
  starting just after the voice starts; the beat lasts until both the voice and the actions are done;
- `cue(0.6)` lets the next action wait until 60% of the sentence has been spoken.

render.py turns the take (take.json plus screenshots) into the video.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

import voice
from playwright.sync_api import Locator, Page
from stage import PUBLIC_URL, Stage, wait_quiet

HERE = Path(__file__).resolve().parent

LEAD = 0.45  # actions start this long after the voice
TAP = 0.8  # video time a tap takes, from the finger landing to the next action
CHAR = 1 / 13  # typing speed: 13 characters a second
SETTLE = 0.6  # extra time to look at a page after a tap changes it
TAIL = 0.35  # silence between sentences


@dataclass
class Beat:
    say: str
    caption: str | None  # the big text beside the phone (None: keep the previous one)
    audio: str = ""
    audio_seconds: float = 0.0
    card: dict | None = None  # a full-screen title card instead of the phone
    clock: float = LEAD
    events: list[dict] = field(default_factory=list)

    @property
    def length(self) -> float:
        return max(self.clock + 0.25, LEAD - 0.3 + self.audio_seconds + TAIL)


class Video:
    def __init__(self, stage: Stage, folder: Path, number: int, title: str, slug: str):
        self.stage, self.folder, self.number, self.title, self.slug = stage, folder, number, title, slug
        if folder.exists():
            shutil.rmtree(folder)
        (folder / "shots").mkdir(parents=True)
        self.beats: list[Beat] = []
        self.shots = 0
        self.page: Page | None = None
        self.device = "phone"
        self.chrome = "safari"
        self.zoom_state = None
        self.main: Page | None = None  # while a popup window is open: the page it sits on
        self.popup_at = (0.0, 0.0)  # where the popup's page starts, in the main page's CSS pixels

    # ---------- narration ----------

    def say(self, text: str, caption: str | None = None) -> Video:
        path, seconds = voice.speak(text)
        self.beats.append(Beat(text, caption, str(path), seconds))
        return self

    def card(self, title: str, subtitle: str, say: str) -> Video:
        """A title card with narration (the first beat of every video)."""
        self.say(say)
        self.beat.card = {"title": title, "subtitle": subtitle}
        return self

    @property
    def beat(self) -> Beat:
        return self.beats[-1]

    def cue(self, fraction: float) -> Video:
        """The next action waits until this share of the sentence has been spoken."""
        self.beat.clock = max(self.beat.clock, LEAD - 0.3 + fraction * self.beat.audio_seconds)
        return self

    def wait(self, seconds: float) -> Video:
        self.beat.clock += seconds
        return self

    def _event(self, kind: str, **data) -> None:
        self.beat.events.append({"t": round(self.beat.clock, 3), "type": kind, **data})

    # ---------- the screen ----------

    def use(self, user: str, device: str = "phone", chrome: str = "safari") -> Page:
        """Show this person's browser on this device from now on. chrome: "safari" (address bar) or "app"."""
        self.page = self.stage.page(user, device)
        self.device, self.chrome = device, chrome
        return self.page

    def shot(self, fade: bool = True) -> None:
        self.shots += 1
        name = f"{self.shots:04d}.png"
        if self.main is not None:
            _with_popup(self.main, self.page, self.popup_at, self.folder / "shots" / name)
        else:
            self.page.screenshot(path=self.folder / "shots" / name)
        url = (self.main or self.page).url
        host = re.sub(r"^https?://([^/]+).*", r"\1", url) if url.startswith("http") else ""
        self._event("frame", img=name, device=self.device, chrome=self.chrome, fade=fade, host=host)

    def goto(self, path: str, fade: bool = True) -> Video:
        url = path if path.startswith(("http://", "https://", "file:")) else PUBLIC_URL + path
        self.page.goto(url)
        wait_quiet(self.page, 700)
        self.shot(fade)
        return self

    def wait_for(self, selector: str, timeout: float = 20) -> Video:
        """Wait (in real time, not video time) until something has appeared, then show it."""
        self.page.locator(selector).first.wait_for(state="attached", timeout=timeout * 1000)
        wait_quiet(self.page, 400)
        self.shot()
        return self

    def refresh(self) -> Video:
        """A new screenshot of the page as it is now (after something changed by itself)."""
        wait_quiet(self.page, 300)
        self.shot(fade=True)
        return self

    def _locate(self, target: str | Locator) -> Locator:
        loc = self.page.locator(target) if isinstance(target, str) else target
        return loc.first

    def _box(self, loc: Locator) -> dict:
        box = loc.bounding_box()
        if box is None:
            raise RuntimeError(f"not visible: {loc}")
        return box

    def _screen(self, box: dict) -> dict:
        """A box in the current page, in screen (main page) coordinates: inside a popup, shifted."""
        if self.main is None:
            return box
        return dict(box, x=box["x"] + self.popup_at[0], y=box["y"] + self.popup_at[1])

    def popup(self, page: Page | None, width: int = 540, height: int = 400) -> Video:
        """Film a small window (e.g. the bookmarklet's) over the current page; None: it has closed."""
        if page is None:
            self.page, self.main = self.main or self.page, None
            self.shot()
            return self
        page.set_viewport_size({"width": width, "height": height})
        wait_quiet(page, 500)
        view = self.page.viewport_size
        self.main, self.page = self.page, page
        self.popup_at = ((view["width"] - width) / 2, (view["height"] - height) / 2 - 40 + POPUP_BAR)
        self.shot()
        return self

    def _into_view(self, loc: Locator) -> None:
        """Scroll gently (in frames) until the element is comfortably on screen."""
        box = self._box(loc)
        vh = self.page.viewport_size["height"]
        if 60 <= box["y"] and box["y"] + box["height"] <= vh - 40:
            return
        self.scroll(box["y"] - vh * 0.35, within=loc)

    def tap(self, target: str | Locator, settle: float = SETTLE, fade: bool = True, scroll: bool = True,
            force: bool = False, press: bool = True) -> Video:
        """Tap an element. force: tap where it is even if something lies on top (highlights in the PDF).
        press=False: show the tap without pressing (for a button that would leave the demo)."""
        loc = self._locate(target)
        if scroll:
            self._into_view(loc)
        box = self._box(loc)
        where = self._screen(box)
        self._event("tap", x=where["x"] + where["width"] / 2, y=where["y"] + where["height"] / 2)
        self.beat.clock += 0.25
        if not press:
            pass  # only show the tap (e.g. a button that would leave the demo)
        elif force:
            self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        else:
            loc.click()
        wait_quiet(self.page, 350)
        self.shot(fade)
        self.beat.clock += TAP - 0.25 + settle
        return self

    def choose(self, target: str | Locator, label: str, settle: float = SETTLE) -> Video:
        """Pick an option in a <select>. The phone's own picker can't be filmed, so a menu like it is drawn
        over the page for the moment of choosing; then the real option is selected."""
        loc = self._locate(target)
        self._into_view(loc)
        box = self._box(loc)
        self._event("tap", x=box["x"] + box["width"] / 2, y=box["y"] + box["height"] / 2)
        self.beat.clock += 0.25
        self.page.evaluate(_MENU_JS, [loc.element_handle(), label])
        self.shot()
        self.beat.clock += 0.7
        pick = self.page.locator("#rec-menu [data-pick]").first
        b = self._box(pick)
        self._event("tap", x=b["x"] + b["width"] / 2, y=b["y"] + b["height"] / 2)
        self.beat.clock += 0.3
        self.page.evaluate("document.getElementById('rec-menu')?.remove()")
        loc.select_option(label=label)
        wait_quiet(self.page, 500)
        self.shot()
        self.beat.clock += TAP - 0.25 + settle
        return self

    def type(self, target: str | Locator, text: str, enter: bool = False, tap: bool = True) -> Video:
        loc = self._locate(target)
        if tap:
            self.tap(loc, settle=0.1, fade=False)
        else:
            loc.focus()
        for ch in text:
            self.page.keyboard.type(ch)
            self.beat.clock += CHAR
            if ch != " ":
                self.shot(fade=False)
        if enter:
            self.beat.clock += 0.35
            self.page.keyboard.press("Enter")
            wait_quiet(self.page, 600)
            self.shot()
            self.beat.clock += SETTLE
        return self

    def scroll(self, by: float | str | Locator, within: str | Locator | None = None, seconds: float = 0.7,
               steps: int = 9) -> Video:
        """Scroll smoothly: by this many pixels (the page, or the scrolling element around `within`), or
        until an element is a third of the way down the screen."""
        if isinstance(by, (int, float)):
            delta = by
        else:
            loc = self._locate(by)
            delta, within = self._box(loc)["y"] - self.page.viewport_size["height"] * 0.3, loc
        handle = self._scroller(within)
        start = self.page.evaluate("el => el.scrollTop", handle)
        target = self.page.evaluate("([el, y]) => Math.max(0, Math.min(y, el.scrollHeight - el.clientHeight))",
                                    [handle, start + delta])
        if abs(target - start) < 4:
            return self
        for i in range(1, steps + 1):
            f = i / steps
            ease = f * f * (3 - 2 * f)
            self.page.evaluate("([el, y]) => { el.scrollTop = y }", [handle, start + (target - start) * ease])
            self.page.wait_for_timeout(60)
            self.beat.clock += seconds / steps
            self.shot(fade=False)
        wait_quiet(self.page, 200)
        return self

    def _scroller(self, within):
        """The element that scrolls: the nearest scrolling ancestor of `within`, else the page."""
        el = self._locate(within).element_handle() if within is not None else None
        return self.page.evaluate_handle("""el => {
            for (let n = el; n && n !== document.body; n = n.parentElement) {
              const s = getComputedStyle(n);
              if (/(auto|scroll)/.test(s.overflowY) && n.scrollHeight > n.clientHeight) return n;
            }
            return document.scrollingElement;
        }""", el)

    def spot(self, target: str | Locator | None, pad: float = 6) -> Video:
        """Dim the screen except around this element, until spot(None) or the next page."""
        if target is None:
            self._event("spot", rect=None)
            return self
        loc = self._locate(target)
        self._into_view(loc)
        b = self._screen(self._box(loc))
        self._event("spot", rect=[b["x"] - pad, b["y"] - pad, b["width"] + 2 * pad, b["height"] + 2 * pad])
        return self

    def zoom(self, target: str | Locator | dict | None, factor: float = 1.6) -> Video:
        """Move the camera in on an element (None: back out). The screen stays sharp: shots are 3× size."""
        if target is None:
            self._event("camera", cx=None)
            self.beat.clock += 0.5
            return self
        if isinstance(target, dict):  # a box on screen: {"x", "y", "width", "height"}
            b = target
        else:
            loc = self._locate(target)
            self._into_view(loc)
            b = self._screen(self._box(loc))
        view = (self.main or self.page).viewport_size
        fit = min(view["width"] / (b["width"] + 24), view["height"] / (b["height"] + 24))
        factor = max(1.0, min(factor, fit))  # never so close that the target itself is cut off
        self._event("camera", cx=b["x"] + b["width"] / 2, cy=b["y"] + b["height"] / 2, zoom=factor)
        self.beat.clock += 0.5
        return self

    def run(self, js: str, arg=None, shot: bool = True, fade: bool = True) -> Video:
        """Run JavaScript in the page (for the mock-ups' own steps), then take a screenshot."""
        self.page.evaluate(js, arg)
        if shot:
            wait_quiet(self.page, 250)
            self.shot(fade)
        return self

    def mockup(self, name: str) -> Video:
        """Open one of training/mockups/ (shown as an app: no address bar)."""
        self.chrome = "app"
        return self.goto((HERE / "mockups" / name).as_uri())

    def api(self, user: str, method: str, path: str, **kw):
        """The demo server's API as this person, e.g. to look up an ID the script needs."""
        r = self.stage.http.request(method, path, headers={"Cookie": f"articledb_session={self.stage.server.sessions[user]}"},
                                    **kw)
        r.raise_for_status()
        return r.json()

    # ---------- saving ----------

    def save(self) -> Path:
        take = {"number": self.number, "title": self.title, "slug": self.slug,
                "beats": [{**asdict(b), "length": b.length} for b in self.beats]}
        path = self.folder / "take.json"
        path.write_text(json.dumps(take, indent=1))
        return path


# A menu like the phone's own picker, drawn under a <select> while recording.
_MENU_JS = """([sel, pick]) => {
  const r = sel.getBoundingClientRect();
  const menu = document.createElement('div');
  menu.id = 'rec-menu';
  menu.style.cssText = `position:fixed;left:${Math.max(8, r.left)}px;top:${r.bottom + 6}px;min-width:${Math.max(220, r.width)}px;
    background:rgba(250,250,252,.97);border-radius:14px;box-shadow:0 12px 40px rgba(0,0,0,.28);z-index:99999;
    font:16px -apple-system,system-ui,sans-serif;color:#111;overflow:hidden;backdrop-filter:blur(12px)`;
  for (const o of sel.options) {
    const row = document.createElement('div');
    const sep = o.disabled && /^[─-]+$/.test(o.text.trim());
    if (sep) { row.style.cssText = 'height:7px;background:rgba(0,0,0,.07)'; menu.appendChild(row); continue; }
    row.style.cssText = 'padding:11px 16px 11px 38px;position:relative;border-top:1px solid rgba(0,0,0,.07);white-space:nowrap';
    row.textContent = o.text;
    if (o.selected) row.insertAdjacentHTML('afterbegin', '<span style="position:absolute;left:14px">✓</span>');
    if (o.text === pick) { row.dataset.pick = '1'; }
    menu.appendChild(row);
  }
  document.body.appendChild(menu);
}"""


POPUP_BAR = 30  # the popup window's title bar, CSS px


def _with_popup(main: Page, popup: Page, at: tuple[float, float], path: Path) -> None:
    """A screenshot of the main page with the popup window drawn over it (title bar, shadow)."""
    import io

    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    base = Image.open(io.BytesIO(main.screenshot())).convert("RGB")
    win = Image.open(io.BytesIO(popup.screenshot())).convert("RGB")
    k = base.width / main.viewport_size["width"]
    x, y = round(at[0] * k), round(at[1] * k)
    bar = round(POPUP_BAR * k)
    frame = Image.new("RGB", (win.width, win.height + bar), (236, 236, 240))
    frame.paste(win, (0, bar))
    d = ImageDraw.Draw(frame)
    for j, c in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
        d.ellipse([(12 + j * 18) * k, 10 * k, (22 + j * 18) * k, 20 * k], fill=c)
    host = re.sub(r"^https?://([^/]+).*", r"\1", popup.url)
    try:
        f = ImageFont.truetype(str(HERE / ".cache" / "fonts" / "Inter.ttf"), round(13 * k))
    except OSError:
        f = ImageFont.load_default()
    d.text(((win.width - d.textlength(host, font=f)) / 2, 7 * k), host, font=f, fill=(60, 60, 67))
    shadow = Image.new("L", base.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle([x, y - bar + 12 * k, x + frame.width, y + win.height + 16 * k],
                                             round(10 * k), fill=110)
    shadow = shadow.filter(ImageFilter.GaussianBlur(14 * k))
    base = Image.composite(Image.new("RGB", base.size, (0, 0, 0)), base, shadow)
    mask = Image.new("L", frame.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, frame.width - 1, frame.height - 1], round(10 * k), fill=255)
    base.paste(frame, (x, y - bar), mask)
    base.save(path)
