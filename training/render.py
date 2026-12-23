"""A take (take.json + screenshots) → an MP4 with the narration, plus .srt subtitles.

The frame is 1920×1080: the phone (or a laptop's browser window) on the left, and on the right the key
point of the moment in large type with the narration below it, so the video also works without sound.
"""

from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/inter/Inter%5Bopsz,wght%5D.ttf"
FONT = HERE / ".cache" / "fonts" / "Inter.ttf"

W, H, FPS = 1920, 1080, 30
VOICE_AT = 0.15  # the voice starts this long into each beat (recorder.LEAD - 0.3)
FADE = 0.2  # crossfade between screens
CAM = 0.6  # camera moves
VIDEOS = len(list((Path(__file__).parent / "videos").glob("v[0-9]*.py")))  # "TRAINING 2 OF 4"
OUTRO = 1.2

BLUE = (44, 91, 214)
YELLOW = (255, 210, 0)
INK = (255, 255, 255)
MUTED = (200, 212, 240)
LABEL = (150, 176, 255)

PHONE_VIEW = (390, 720)  # stage.PHONE's viewport, CSS pixels
STATUS, BOTTOM = 50, 74  # drawn above and below it: 50 + 720 + 74 = an 844-point iPhone screen
PHONE_SCALE = 1.12
LAPTOP_VIEW = (1280, 800)
LAPTOP_SCALE = 0.84


def font(size: int, weight: int = 400) -> ImageFont.FreeTypeFont:
    return _font(size, weight)


@lru_cache(maxsize=64)
def _font(size, weight):
    if not FONT.exists():
        import httpx

        FONT.parent.mkdir(parents=True, exist_ok=True)
        FONT.write_bytes(httpx.get(FONT_URL, follow_redirects=True, timeout=120).content)
    f = ImageFont.truetype(str(FONT), size)
    f.set_variation_by_axes([min(32, max(14, size)), weight])
    return f


def wrap(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=f) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def ease(f: float) -> float:
    f = min(1.0, max(0.0, f))
    return f * f * (3 - 2 * f)


@lru_cache(maxsize=1)
def background() -> Image.Image:
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    t = (x / W * 0.55 + y / H * 0.45)[..., None]
    a, b = np.array([12, 20, 46], np.float32), np.array([26, 52, 128], np.float32)
    img = a * (1 - t) + b * t
    glow = np.exp(-(((x - 520) / 700) ** 2 + ((y - 540) / 520) ** 2))[..., None] * 22
    return Image.fromarray(np.clip(img + glow, 0, 255).astype(np.uint8))


def rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius, fill=255)
    return m


class Take:
    def __init__(self, folder: Path):
        self.folder = folder
        self.data = json.loads((folder / "take.json").read_text())
        self.beats = self.data["beats"]
        t = 0.0
        self.events = []  # (time, beat index, event)
        for i, b in enumerate(self.beats):
            b["start"] = t
            for e in b["events"]:
                self.events.append((t + e["t"], i, e))
            t += b["length"]
        self.length = t + OUTRO
        self.events.sort(key=lambda x: x[0])

    @lru_cache(maxsize=24)  # noqa: B019 (one Take per render)
    def shot(self, name: str) -> Image.Image:
        return Image.open(self.folder / "shots" / name).convert("RGB")

    def beat_at(self, t: float) -> int:
        i = 0
        for j, b in enumerate(self.beats):
            if b["start"] <= t:
                i = j
        return i

    def state(self, t: float) -> dict:
        """What is on screen at time t."""
        i = self.beat_at(t)
        frame = prev = None
        frame_t = -1.0
        cam_from = cam_to = None
        cam_t = -1.0
        spot, spot_t = None, 0.0
        taps = []
        for et, bi, e in self.events:
            if et > t:
                break
            if e["type"] == "frame":
                if frame and frame["device"] != e["device"]:
                    cam_from = cam_to = None  # a new device starts with the camera out
                prev, frame, frame_t = frame, e, et
            elif e["type"] == "camera":
                cam_from = self._camera_now(cam_from, cam_to, cam_t, et)
                cam_to = None if e["cx"] is None else (e["cx"], e["cy"], e["zoom"])
                cam_t = et
            elif e["type"] == "spot":
                spot, spot_t = (e["rect"], bi), et
            elif e["type"] == "tap" and t - et < 0.7:
                taps.append((e["x"], e["y"], t - et))
        if spot and spot[1] != i:
            spot = None
        caption = next((b["caption"] for b in reversed(self.beats[: i + 1]) if b["caption"]), "")
        return {"beat": i, "frame": frame, "prev": prev, "frame_age": t - frame_t,
                "camera": self._camera_now(cam_from, cam_to, cam_t, t), "spot": spot[0] if spot else None,
                "spot_age": t - spot_t, "taps": taps, "caption": caption}

    @staticmethod
    def _camera_now(cam_from, cam_to, cam_t, t):
        f = ease((t - cam_t) / CAM) if cam_t >= 0 else 1.0
        if f >= 1 or cam_from == cam_to:
            return cam_to
        a = cam_from or (None, None, 1.0)
        b = cam_to or (None, None, 1.0)
        z = a[2] + (b[2] - a[2]) * f
        if a[0] is None:
            return (b[0], b[1], z)
        if b[0] is None:
            return (a[0], a[1], z)
        return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, z)


# ---------- drawing ----------

def view_of(device: str):
    return (PHONE_VIEW, PHONE_SCALE) if device == "phone" else (LAPTOP_VIEW, LAPTOP_SCALE)


def camera_box(camera, view):
    """The part of the viewport (CSS px) the camera shows: x0, y0, zoom."""
    vw, vh = view
    if camera is None or camera[2] <= 1.001:
        return 0.0, 0.0, 1.0
    cx, cy, z = camera
    w, h = vw / z, vh / z
    return min(max(cx - w / 2, 0), vw - w), min(max(cy - h / 2, 0), vh - h), z


def viewport_image(take: Take, frame: dict, camera, spot, spot_age, taps) -> Image.Image:
    view, scale = view_of(frame["device"])
    out_w, out_h = round(view[0] * scale), round(view[1] * scale)
    img = take.shot(frame["img"])
    k = img.width / view[0]  # screenshot pixels per CSS pixel
    x0, y0, z = camera_box(camera, view)
    crop = (x0 * k, y0 * k, (x0 + view[0] / z) * k, (y0 + view[1] / z) * k)
    screen = img.resize((out_w, out_h), Image.LANCZOS, box=crop)

    def to_out(x, y):
        return (x - x0) * z * scale, (y - y0) * z * scale

    if spot:
        a = ease(spot_age / 0.3)
        x, y, w, h = spot
        (sx0, sy0), (sx1, sy1) = to_out(x, y), to_out(x + w, y + h)
        mask = Image.new("L", screen.size, int(115 * a))
        ImageDraw.Draw(mask).rounded_rectangle([sx0, sy0, sx1, sy1], 12, fill=0)
        screen = Image.composite(Image.new("RGB", screen.size, (10, 16, 40)), screen, mask)
        ring = Image.new("RGBA", screen.size, (0, 0, 0, 0))
        ImageDraw.Draw(ring).rounded_rectangle([sx0, sy0, sx1, sy1], 12, outline=(*YELLOW, int(255 * a)), width=4)
        screen.paste(ring, (0, 0), ring)
    if taps:
        layer = Image.new("RGBA", screen.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for x, y, age in taps:
            px, py = to_out(x, y)
            f = age / 0.7
            r = 16 + 26 * ease(f)
            d.ellipse([px - r, py - r, px + r, py + r], outline=(255, 255, 255, int(230 * (1 - f))), width=4)
            if age < 0.35:
                d.ellipse([px - 18, py - 18, px + 18, py + 18], fill=(*BLUE, int(150 * (1 - age / 0.35))),
                          outline=(255, 255, 255, int(200 * (1 - age / 0.35))), width=2)
        screen.paste(layer, (0, 0), layer)
    return screen


def edge_color(img: Image.Image, top: bool) -> tuple:
    row = img.crop((0, 0 if top else img.height - 2, img.width, 2 if top else img.height)).resize((1, 1))
    return row.getpixel((0, 0))


def lum(c) -> float:
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def phone(take: Take, st: dict) -> Image.Image:
    """The phone, screen and body, as an RGBA image."""
    frame = st["frame"]
    s = PHONE_SCALE
    view = viewport_image(take, frame, st["camera"], st["spot"], st["spot_age"], st["taps"])
    sw, sh = round(390 * s), round((STATUS + 720 + BOTTOM) * s)
    screen = Image.new("RGB", (sw, sh), edge_color(view, True))
    screen.paste(view, (0, round(STATUS * s)))
    d = ImageDraw.Draw(screen)
    # Status bar: the time, the Dynamic Island, battery.
    top = edge_color(view, True)
    fg = (0, 0, 0) if lum(top) > 140 else (255, 255, 255)
    d.text((round(46 * s), round(17 * s)), "9:41", font=font(round(17 * s), 600), fill=fg)
    d.rounded_rectangle([sw / 2 - 62 * s, 11 * s, sw / 2 + 62 * s, 46 * s], round(18 * s), fill=(0, 0, 0))
    bx = sw - 60 * s
    d.rounded_rectangle([bx, 19 * s, bx + 26 * s, 32 * s], round(4 * s), outline=fg, width=2)
    d.rounded_rectangle([bx + 2.5 * s, 21.5 * s, bx + 20 * s, 29.5 * s], round(2 * s), fill=fg)
    for j, hgt in enumerate((5, 7, 9, 11)):
        x = sw - 100 * s + j * 5.5 * s
        d.rounded_rectangle([x, (31 - hgt) * s, x + 3.5 * s, 31 * s], 1, fill=fg)
    # Bottom: Safari's address bar, or an app's home indicator.
    by = round((STATUS + 720) * s)
    if frame["chrome"] == "safari":
        d.rectangle([0, by, sw, sh], fill=(246, 246, 248))
        d.line([0, by, sw, by], fill=(220, 220, 226), width=1)
        pill = [14 * s, by + 8 * s, sw - 14 * s, by + 46 * s]
        d.rounded_rectangle(pill, round(13 * s), fill=(255, 255, 255), outline=(225, 225, 232))
        host = frame.get("host") or ""
        f = font(round(15 * s), 500)
        tw = d.textlength(host, font=f)
        lock_x = sw / 2 - tw / 2 - 12 * s
        d.text((sw / 2 - tw / 2 + 4 * s, by + 17 * s), host, font=f, fill=(20, 20, 24))
        d.rounded_rectangle([lock_x - 4 * s, by + 25 * s, lock_x + 5 * s, by + 33 * s], 2, fill=(60, 60, 67))
        d.arc([lock_x - 3 * s, by + 19 * s, lock_x + 4 * s, by + 29 * s], 180, 360, fill=(60, 60, 67), width=2)
        d.rounded_rectangle([sw / 2 - 67 * s, sh - 12 * s, sw / 2 + 67 * s, sh - 7 * s], 3, fill=(0, 0, 0))
    else:
        bottom = edge_color(view, False)
        d.rectangle([0, by, sw, sh], fill=bottom)
        ind = (0, 0, 0) if lum(bottom) > 140 else (255, 255, 255)
        d.rounded_rectangle([sw / 2 - 67 * s, sh - 12 * s, sw / 2 + 67 * s, sh - 7 * s], 3, fill=ind)
    bezel = round(13 * s)
    body = Image.new("RGBA", (sw + 2 * bezel, sh + 2 * bezel), (0, 0, 0, 0))
    bd = ImageDraw.Draw(body)
    bd.rounded_rectangle([0, 0, body.width - 1, body.height - 1], round(62 * s), fill=(18, 18, 22))
    bd.rounded_rectangle([2, 2, body.width - 3, body.height - 3], round(61 * s), outline=(70, 72, 82), width=3)
    body.paste(screen, (bezel, bezel), rounded_mask(screen.size, round(50 * s)))
    return body


def laptop(take: Take, st: dict) -> Image.Image:
    frame = st["frame"]
    view = viewport_image(take, frame, st["camera"], st["spot"], st["spot_age"], st["taps"])
    bar = 44
    win = Image.new("RGBA", (view.width, view.height + bar), (0, 0, 0, 0))
    d = ImageDraw.Draw(win)
    d.rounded_rectangle([0, 0, win.width - 1, win.height - 1], 12, fill=(236, 236, 240))
    for j, c in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
        d.ellipse([16 + j * 22, 16, 28 + j * 22, 28], fill=c)
    d.rounded_rectangle([win.width / 2 - 260, 9, win.width / 2 + 260, 35], 8, fill=(255, 255, 255))
    host = frame.get("host") or ""
    f = font(16, 500)
    d.text((win.width / 2 - d.textlength(host, font=f) / 2, 13), host, font=f, fill=(40, 40, 46))
    mask = Image.new("L", view.size, 255)
    ImageDraw.Draw(mask).rectangle([0, 0, view.width, view.height], fill=255)
    win.paste(view, (0, bar))
    corner = rounded_mask(win.size, 12)
    win.putalpha(corner)
    return win


def text_panel(take: Take, base: Image.Image, x0: int, width: int, caption: str, subtitle: str) -> None:
    d = ImageDraw.Draw(base)
    n = take.data["number"]
    label = f"ARTICLE LIBRARY · TRAINING {n} OF {VIDEOS}"
    d.text((x0, 120), label, font=font(24, 650), fill=LABEL)
    d.text((x0, 160), take.data["title"], font=font(34, 500), fill=MUTED)
    y = 330
    cf = font(66 if len(caption) < 60 else 56, 750)
    for line in wrap(d, caption, cf, width):
        d.text((x0, y), line, font=cf, fill=INK)
        y += round(cf.size * 1.18)
    y += 34
    d.rounded_rectangle([x0, y, x0 + 72, y + 6], 3, fill=YELLOW)
    y += 40
    sf_ = font(33, 420)
    for line in wrap(d, subtitle, sf_, width):
        d.text((x0, y), line, font=sf_, fill=MUTED)
        y += round(sf_.size * 1.42)


def title_card(take: Take, beat: dict) -> Image.Image:
    img = background().copy()
    d = ImageDraw.Draw(img)
    cx = W // 2
    # The app's icon, large.
    s = 5
    ix, iy = cx - 16 * s, 300
    d.rounded_rectangle([ix + 5 * s, iy + 3 * s, ix + 27 * s, iy + 29 * s], 3 * s, fill=BLUE)
    for yy, ww, col in ((9, 14, (255, 255, 255)), (14, 14, YELLOW), (19, 10, (255, 255, 255))):
        d.rounded_rectangle([ix + 9 * s, iy + yy * s, ix + (9 + ww) * s, iy + (yy + 2.5) * s], s, fill=col)
    label = f"ARTICLE LIBRARY · TRAINING {take.data['number']} OF {VIDEOS}"
    f = font(28, 650)
    d.text((cx - d.textlength(label, font=f) / 2, 520), label, font=f, fill=LABEL)
    tf = font(84, 780)
    y = 580
    for line in wrap(d, beat["card"]["title"], tf, 1500):
        d.text((cx - d.textlength(line, font=tf) / 2, y), line, font=tf, fill=INK)
        y += 100
    sf_ = font(40, 420)
    y += 20
    for line in wrap(d, beat["card"]["subtitle"], sf_, 1300):
        d.text((cx - d.textlength(line, font=sf_) / 2, y), line, font=sf_, fill=MUTED)
        y += 56
    return img


class Renderer:
    def __init__(self, take: Take):
        self.take = take
        self._panel_key = None
        self._panel = None

    def base(self, device: str, caption: str, subtitle: str) -> Image.Image:
        key = (device, caption, subtitle)
        if key != self._panel_key:
            img = background().copy()
            if device == "phone":
                text_panel(self.take, img, 880, 900, caption, subtitle)
            else:
                text_panel(self.take, img, 1250, 600, caption, subtitle)
            self._panel_key, self._panel = key, img
        return self._panel

    def frame(self, t: float) -> Image.Image:
        st = self.take.state(t)
        beat = self.take.beats[st["beat"]]
        if beat.get("card") or st["frame"] is None:
            return title_card(self.take, beat if beat.get("card") else self.take.beats[0])
        img = self.compose(st, beat)
        if st["prev"] is not None and st["frame"].get("fade") and st["frame_age"] < FADE:
            before = dict(st, frame=st["prev"], taps=[])
            if st["prev"]["device"] != st["frame"]["device"]:
                before["camera"] = None
            img = Image.blend(self.compose(before, beat), img, ease(st["frame_age"] / FADE))
        return img

    def compose(self, st: dict, beat: dict) -> Image.Image:
        device = st["frame"]["device"]
        img = self.base(device, st["caption"], beat["say"]).copy()
        if device == "phone":
            body = phone(self.take, st)
            img.paste(body, (480 - body.width // 2, (H - body.height) // 2), body)
        else:
            win = laptop(self.take, st)
            shadow = Image.new("RGBA", (win.width + 80, win.height + 80), (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rounded_rectangle([40, 50, win.width + 40, win.height + 40], 14, fill=(0, 0, 0, 120))
            shadow = shadow.filter(ImageFilter.GaussianBlur(18))
            x, y = 70, (H - win.height) // 2
            img.paste(shadow, (x - 40, y - 40), shadow)
            img.paste(win, (x, y), win)
        return img


def soundtrack(take: Take, path: Path) -> None:
    rate = 24000
    out = np.zeros(int((take.length + 1) * rate), np.float32)
    for b in take.beats:
        samples, r = sf.read(b["audio"], dtype="float32")
        assert r == rate
        at = int((b["start"] + VOICE_AT) * rate)
        out[at: at + len(samples)] += samples[: len(out) - at]
    sf.write(path, out, rate)


def subtitles(take: Take, path: Path) -> None:
    def ts(t):
        ms = round(t * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    lines = []
    for i, b in enumerate(take.beats, 1):
        start = b["start"] + VOICE_AT
        lines += [str(i), f"{ts(start)} --> {ts(start + b['audio_seconds'])}", b["say"], ""]
    path.write_text("\n".join(lines))


def render(folder: Path, out_dir: Path, preview: float | None = None) -> Path:
    """Render a take. preview: only write a still of the frame at that time (seconds), for checking."""
    take = Take(folder)
    renderer = Renderer(take)
    name = f"{take.data['number']:02d}-{take.data['slug']}"
    out_dir.mkdir(parents=True, exist_ok=True)
    if preview is not None:
        path = out_dir / f"{name}-at-{preview:.1f}s.png"
        renderer.frame(preview).save(path)
        return path
    audio = folder / "voice.wav"
    soundtrack(take, audio)
    subtitles(take, out_dir / f"{name}.srt")
    video = out_dir / f"{name}.mp4"
    frames = int(take.length * FPS)
    ff = subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
        "-r", str(FPS), "-i", "-", "-i", str(audio),
        "-vf", f"fade=t=out:st={take.length - 0.6:.2f}:d=0.6",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-shortest", str(video),
    ], stdin=subprocess.PIPE)
    last_key, last_bytes = None, b""
    for n in range(frames):
        t = n / FPS
        st = take.state(t)
        key = _still_key(st, take, t)
        if key is None or key != last_key:
            last_bytes = renderer.frame(t).tobytes()
            last_key = key
        ff.stdin.write(last_bytes)
    ff.stdin.close()
    if ff.wait():
        raise RuntimeError("ffmpeg failed")
    return video


def _still_key(st: dict, take: Take, t: float):
    """A key that stays the same while nothing on screen moves (so the frame can be reused), or None."""
    if st["taps"] or st["frame_age"] < FADE or st["spot_age"] < 0.35:
        return None
    if any(e["type"] == "camera" and 0 <= t - et < CAM for et, _, e in take.events):
        return None
    frame = st["frame"]
    return (st["beat"], frame["img"] if frame else None, st["camera"], tuple(st["spot"] or ()), st["caption"])
