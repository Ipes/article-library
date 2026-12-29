"""Saving web pages into the library.

A saved page becomes an article like any other: the page is cleaned up (the article text and its
images, without menus, ads or trackers), laid out as a PDF, and that PDF goes through the same
parsing, indexing, highlighting and annotation as an uploaded one. What was captured is kept next
to it in web/<web_id>/, so a page can be processed again later even if it has gone from the web:

    web/<web_id>/page.html     the page as captured (fetched by the server, or sent by the browser);
                               kept KEEP_CAPTURE_DAYS once the page is saved, and never copied to
                               another library (it may hold more than the article, e.g. from a
                               page behind a sign-in)
    web/<web_id>/images/       the article's images, as used in the PDF
    web/<web_id>/meta.json     what was read from the page: title, authors, date, site, ...

Fetching is guarded: the server only ever connects to public internet addresses, never to itself,
the other containers (Ollama) or the cloud's metadata service, also not through a redirect.
Pages are saved one at a time for everyone, so each gets a limited time (FETCH_SECONDS for everything
that is fetched, LAYOUT_SECONDS for the PDF), and pictures a limited size.
"""

import codecs
import hashlib
import html as htmllib
import io
import ipaddress
import json
import logging
import math
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpcore
import httpx
import lxml.html
import pymupdf
import trafilatura
from PIL import Image

from . import config, db
from .storage import Room, StorageFull

log = logging.getLogger("articledb.webpages")

FETCH_TIMEOUT = 20  # without any answer
FETCH_SECONDS = 90  # for a page with all its images, however slowly they trickle in
LAYOUT_SECONDS = 120
SVG_SECONDS = 10
MAX_URL = 2000
KEEP_CAPTURE_DAYS = 30
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 15_000_000
MAX_IMAGE_BYTES = 10_000_000
MAX_IMAGES = 40
MAX_IMAGE_PIXELS = 40_000_000  # opened, a picture takes 4 bytes a pixel, however small its file is
MIN_IMAGE_PX = 64  # smaller images are icons, avatars, spacers or tracking pixels
MIN_LEAD_IMAGE_PX = 300
# Sites refuse or strip pages for clients that don't look like a browser.
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

# The reading PDF: narrow pages, so it reads at full width on a phone without zooming.
PAGE_W, PAGE_H, MARGIN = 400, 680, 30
MAX_IMAGE_H = PAGE_H - 2 * MARGIN - 60  # room on a page for an image, with its margins and a caption line
MAX_PDF_PAGES = 1000  # MuPDF starts over when it can't place something; stop it there
CSS = """
body { font-family: sans-serif; font-size: 11pt; line-height: 1.45; }
h1 { font-size: 19pt; line-height: 1.2; margin: 0 0 6pt 0; }
h2 { font-size: 14pt; margin: 14pt 0 4pt 0; }
h3 { font-size: 12.5pt; margin: 12pt 0 4pt 0; }
h4, h5, h6 { font-size: 11pt; margin: 10pt 0 4pt 0; }
p { margin: 0 0 7pt 0; }
.lead { font-size: 12pt; line-height: 1.35; margin: 0 0 9pt 0; }
.byline { font-size: 9pt; color: #555; margin-bottom: 2pt; }
.source { font-size: 8.5pt; color: #777; margin-bottom: 12pt; }
img { margin: 4pt 0 2pt 0; }
.caption { font-size: 9pt; color: #555; margin-bottom: 9pt; }
blockquote { margin: 6pt 0 8pt 12pt; color: #333; }
pre, code { font-family: monospace; font-size: 9pt; }
pre { white-space: pre-wrap; }
table { font-size: 9pt; }
td, th { padding: 1pt 4pt; }
table.small, table.small code { font-size: 7pt; }
"""

# Images from these hosts are ads or trackers, never part of an article.
AD_HOSTS = (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "adservice.google.", "amazon-adsystem.com",
    "taboola.com", "outbrain.com", "criteo.com", "criteo.net", "adnxs.com", "scorecardresearch.com", "quantserve.com",
    "moatads.com", "pubmatic.com", "rubiconproject.com", "openx.net", "facebook.com/tr", "bat.bing.com",
    "pixel.", "analytics.", "ads.", "adserver.", "tracking.",
)
TRACKER_PATH = re.compile(r"(^|/)(rt|pixel|beacon|track(ing)?|spacer|blank|1x1|transparent)\.(gif|png)$", re.IGNORECASE)
# Query parameters that only say where a link was shared from; dropped when comparing addresses.
TRACKING_PARAMS = re.compile(r"^(utm_\w+|fbclid|gclid|dclid|msclkid|igshid|mc_cid|mc_eid|ref_src|ref_url|smid|cmpid)$",
                             re.IGNORECASE)
# Emoji come out as the wrong symbols in the PDF (and as garbage when its text is read back).
EMOJI = re.compile("[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF‍️]")


class FetchError(Exception):
    """A page or image could not be fetched; the message is meant for the user."""


def enabled_for(username: str) -> bool:
    """Whether this user can save web pages (while the feature is being tried out)."""
    return "*" in config.WEB_PAGES_USERS or username.lower() in config.WEB_PAGES_USERS


# ---------- addresses ----------

def check_url(url: str) -> str:
    """The URL, trimmed, if it is a web address the library may save; ValueError otherwise."""
    url = (url or "").strip()
    if len(url) > MAX_URL:
        raise ValueError(f"That address is too long (more than {MAX_URL} characters)")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("That is not a web address (it should start with http:// or https://)")
    return url


def normalize_url(url: str | None) -> str:
    """The address in a form where two links to the same page compare equal: without
    'www.', the fragment, a trailing slash or tracking parameters such as utm_source."""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING_PARAMS.match(k))
    return urlunsplit(("https", host, parts.path.rstrip("/") or "/", urlencode(query), ""))


# IPv6 addresses that networks without IPv4 use to reach an IPv4 address, which is in the last 32 bits.
NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if addr.version == 6:
        inner = addr.ipv4_mapped or addr.sixtofour
        if any(addr in net for net in NAT64):
            inner = ipaddress.ip_address(int(addr) & 0xFFFFFFFF)
        addr = inner or addr
    return addr.is_global and not addr.is_multicast


def _public_address(host: str, port: int) -> str:
    """The address to connect to for `host`: FetchError unless every address it has is public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise FetchError(f"{host} could not be found") from None
    if not infos or not all(_public_ip(info[4][0]) for info in infos):
        raise FetchError(f"{host} is not a public internet address")
    return infos[0][4][0]


def _check_host(host: str, port: int) -> None:
    _public_address(host, port)


def _time_left(until: float, timeout: float | None, error: type[Exception]) -> float | None:
    """The time-out for the next step: as asked, but not past `until`."""
    left = until - time.monotonic()
    if left <= 0:
        raise error("out of time")
    if math.isinf(left):
        return timeout
    return left if timeout is None else min(timeout, left)


class _TimedStream(httpcore.NetworkStream):
    """A connection that can't be read from after `until`. A time-out per read isn't enough: a site that
    sends one byte every few seconds never reaches it."""

    def __init__(self, stream: httpcore.NetworkStream, until: float):
        self._stream, self._until = stream, until

    def read(self, max_bytes, timeout=None):
        return self._stream.read(max_bytes, _time_left(self._until, timeout, httpcore.ReadTimeout))

    def write(self, buffer, timeout=None):
        self._stream.write(buffer, _time_left(self._until, timeout, httpcore.WriteTimeout))

    def close(self):
        self._stream.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        timeout = _time_left(self._until, timeout, httpcore.ConnectTimeout)
        return _TimedStream(self._stream.start_tls(ssl_context, server_hostname, timeout), self._until)

    def get_extra_info(self, info):
        return self._stream.get_extra_info(info)


class _PublicOnly(httpcore.NetworkBackend):
    """Opens connections only to an address checked at that moment, so a name can't resolve to a
    public address for the check and to an internal one for the connection (DNS rebinding). TLS
    still checks the certificate against the host name. Nothing is read after `until`."""

    def __init__(self, until: float = math.inf):
        self._real = httpcore.SyncBackend()
        self._until = until

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = _public_address(host, port)
        timeout = _time_left(self._until, timeout, httpcore.ConnectTimeout)
        return _TimedStream(self._real.connect_tcp(address, port, timeout, local_address, socket_options), self._until)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise FetchError("Not a web address")

    def sleep(self, seconds):
        self._real.sleep(seconds)


def _guarded_transport(until: float = math.inf) -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport()
    pool = transport._pool  # httpx has no public option for this; test_web checks it stays in place
    assert isinstance(pool._network_backend, httpcore.SyncBackend)
    pool._network_backend = _PublicOnly(until)
    return transport


class Fetcher:
    """Fetches pages and images, only from public internet addresses, and for `seconds` in all."""

    def __init__(self, seconds: float | None = None, user_agent: str = USER_AGENT):
        self.until = time.monotonic() + (FETCH_SECONDS if seconds is None else seconds)
        self.client = httpx.Client(
            transport=_guarded_transport(self.until), timeout=FETCH_TIMEOUT, follow_redirects=False, trust_env=False,
            headers={"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.9"},
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.client.close()

    def get(self, url: str, accept: str, max_bytes: int, referer: str | None = None) -> tuple[bytes, str, str]:
        """(content, final URL, content type). Redirects are followed by hand, so each hop is checked."""
        headers = {"Accept": accept, **({"Referer": referer} if referer else {})}
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise FetchError(f"Not a web address: {url[:100]}")
            if time.monotonic() >= self.until:  # before looking up the name, which takes time too
                raise FetchError(f"{parts.hostname} took too long to answer")
            _check_host(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))  # a clear message
            try:
                with self.client.stream("GET", url, headers=headers) as r:  # connects only to public addresses
                    if r.is_redirect and "location" in r.headers:
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code >= 400:
                        raise FetchError(_refusal(parts.hostname, r.status_code))
                    data = bytearray()
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > max_bytes:
                            raise FetchError(f"{parts.hostname} sent more than {max_bytes // 1_000_000} MB")
                    return bytes(data), str(r.url), r.headers.get("content-type", "")
            except httpx.TimeoutException:
                raise FetchError(f"{parts.hostname} took too long to answer") from None
            except httpx.HTTPError as e:
                raise FetchError(f"Could not reach {parts.hostname}: {e.__class__.__name__}") from None
        raise FetchError("Too many redirects")


def _refusal(host: str, status: int) -> str:
    if status in (401, 403, 429, 451):
        return (f"{host} refused to give the page to the library's server ({status}). Save it from your "
                "browser instead, where the page is already open: see “Saving from your browser” on your "
                "Account page.")
    if status in (404, 410):
        return f"{host} says the page does not exist ({status})"
    return f"{host} answered with an error ({status})"


# ---------- cleaning ----------

@dataclass
class Page:
    """A cleaned-up page, ready to be laid out."""

    url: str
    title: str
    authors: list[str] = field(default_factory=list)
    published: str | None = None  # YYYY-MM-DD
    site: str | None = None
    description: str | None = None
    canonical_url: str | None = None
    doi: str | None = None
    lead_image: str | None = None
    body: str = ""  # HTML of the article itself


def _srcset_best(srcset: str) -> str | None:
    """The largest candidate of a srcset ("a.jpg 480w, b.jpg 1080w" or "a.jpg 1x, b.jpg 2x")."""
    # As browsers read it: a URL runs up to whitespace and may itself contain commas (Substack's
    # "w_1456,c_limit,f_webp/..."); only a comma after the URL or its descriptor separates candidates.
    best, best_size = None, -1.0
    rest = srcset
    while rest := rest.lstrip(" \t\n\r\f,"):
        url, rest = re.match(r"(\S*)(.*)", rest, re.DOTALL).groups()
        descriptor = ""
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            descriptor, _, rest = rest.partition(",")
        size = 1.0
        if d := re.fullmatch(r"\s*(\d+(?:\.\d+)?)[wx]\s*", descriptor):
            size = float(d.group(1))
        if url and size > best_size:
            best, best_size = url, size
    return best


# The encodings browsers know, by Python's names. A page may name any encoding, and Python has some that no page uses
# and that a page could abuse: 'punycode' needs hours for 15 MB, 'unicode_escape' gives text that can't be saved.
WEB_ENCODINGS = frozenset(
    "utf-16 utf-16-le utf-16-be cp866 cp874 cp932 cp949 cp1250 cp1251 cp1252 cp1253 cp1254 cp1255 cp1256 cp1257 cp1258"
    " iso8859-2 iso8859-3 iso8859-4 iso8859-5 iso8859-6 iso8859-7 iso8859-8 iso8859-9 iso8859-10 iso8859-11 iso8859-13"
    " iso8859-14 iso8859-15 iso8859-16 tis-620 koi8-r koi8-u mac-roman mac-cyrillic gb2312 gbk gb18030 big5 big5hkscs"
    " euc_jp iso2022_jp shift_jis euc_kr".split())


def _decode(raw: bytes, content_type: str = "") -> str:
    """A page's bytes as text. UTF-8 goes first, whatever the page declares: a page sent by the browser is
    always stored as UTF-8, while its own <meta charset> may be missing (X) or name the encoding it had on
    the web. Text in another encoding is practically never valid UTF-8 by accident."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    declared = [m.group(1) for m in [re.search(r"charset=[\"']?([\w.:-]+)", content_type, re.IGNORECASE)] if m]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        declared.insert(0, "utf-16")
    if m := re.search(rb"(?:charset|encoding)\s*=\s*[\"']?([\w.:-]+)", raw[:5000], re.IGNORECASE):
        declared.append(m.group(1).decode("ascii", "replace"))
    for name in declared:
        try:
            known = codecs.lookup(name).name  # one name for all its spellings
        except (LookupError, ValueError):
            continue
        if known in ("utf-8", "utf-8-sig"):  # with a few broken characters in it
            return raw.decode(known, "replace")
        if known in ("iso8859-1", "ascii"):  # browsers read these as cp1252
            break
        if known in WEB_ENCODINGS:
            return raw.decode(known, "replace")
    return raw.decode("cp1252", "replace")


def _prepare(raw: bytes | str, url: str) -> str:
    """Fix up the page before extraction: resolve lazy-loaded and responsive images to one real,
    absolute, largest-available address, and take images out of <noscript>."""
    text = raw if isinstance(raw, str) else _decode(raw)
    try:  # as bytes in a stated encoding, so the parser doesn't go by what the page declares
        doc = lxml.html.document_fromstring(text.encode("utf-8", "replace"),
                                            parser=lxml.html.HTMLParser(encoding="utf-8"))
    except (lxml.etree.ParserError, ValueError):
        return text
    for ns in list(doc.iter("noscript")):
        inner = ns.text_content() if len(ns) == 0 else lxml.html.tostring(ns, encoding="unicode")
        if "<img" in inner:
            try:
                for img in lxml.html.fragments_fromstring(inner):
                    if not isinstance(img, str):
                        ns.addprevious(img)
            except (lxml.etree.ParserError, ValueError):
                pass
        ns.drop_tree()
    for img in doc.iter("img"):
        candidates = []
        picture = img.getparent()
        if picture is not None and picture.tag == "picture":
            for source in picture.iter("source"):
                if best := _srcset_best(source.get("srcset") or source.get("data-srcset") or ""):
                    candidates.append(best)
        for attr in ("srcset", "data-srcset"):
            if best := _srcset_best(img.get(attr) or ""):
                candidates.append(best)
        for attr in ("data-src", "data-lazy-src", "data-original", "data-hi-res-src", "data-url", "src"):
            value = (img.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                candidates.append(value)
        for attr in ("srcset", "data-srcset", "sizes", "loading", "data-src", "data-lazy-src", "data-original",
                     "data-hi-res-src", "data-url"):
            img.attrib.pop(attr, None)  # trafilatura would prefer some of these over src
        if candidates:
            img.set("src", urljoin(url, candidates[0]))
    return lxml.html.tostring(doc, encoding="unicode")


def _meta_doi(raw: str) -> str | None:
    m = re.search(r'<meta[^>]+name=["\'](?:citation_doi|dc\.identifier|prism\.doi)["\'][^>]+content=["\']'
                  r'(?:doi:|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^"\'\s]+)', raw, re.IGNORECASE)
    return m.group(1) if m else None


def _inline_code(body: str, prepared: str) -> str:
    """Trafilatura writes all code as <pre>, also a word of code within a sentence, which would put
    every such word on a line of its own. Make it <code> again, except where the page itself has a
    code block with that text."""
    try:
        doc = lxml.etree.fromstring(body)  # as XML: an HTML parser ends a <p> at the <pre> inside it
        source = lxml.html.document_fromstring(prepared)
    except (lxml.etree.LxmlError, ValueError):
        return body
    blocks = {" ".join(pre.text_content().split()) for pre in source.iter("pre")}
    for pre in doc.iter("pre"):
        text = pre.text or ""
        in_cell = any(True for _ in pre.iterancestors("td", "th"))
        if len(pre) or "\n" in text.strip() or pre.getparent() is None or pre.getparent().tag == "pre":
            continue
        if in_cell or " ".join(text.split()) not in blocks:
            pre.tag = "code"
    return lxml.etree.tostring(doc, encoding="unicode", method="html")


def extract(raw: bytes | str, url: str) -> Page:
    """The article in a web page: its text, headings, lists, tables and images, without the rest."""
    prepared = _prepare(raw, url)
    meta = trafilatura.extract_metadata(prepared, default_url=url)
    body = trafilatura.extract(
        prepared, url=url, output_format="html", include_images=True, include_tables=True,
        include_formatting=True, include_links=False, include_comments=False,
    )
    if not body:
        raise ValueError("No article text found on this page")
    body = _inline_code(body, prepared)
    title = (meta.title if meta else None) or urlsplit(url).hostname or url
    authors = [a.strip() for a in re.split(r";", meta.author or "") if a.strip()] if meta else []
    return Page(
        url=url, title=title.strip(), authors=authors,
        published=meta.date if meta and meta.date else None,
        site=(meta.sitename if meta else None) or (urlsplit(url).hostname or "").removeprefix("www."),
        description=meta.description if meta else None,
        canonical_url=(meta.url if meta and meta.url and meta.url.startswith("http") else None) or url,
        doi=_meta_doi(prepared), lead_image=meta.image if meta else None, body=body,
    )


def _junk_image(url: str) -> bool:
    parts = urlsplit(url)
    where = f"{parts.hostname or ''}{parts.path}".lower()
    return any(h in where for h in AD_HOSTS) or bool(TRACKER_PATH.search(parts.path))


def _dimensions(data: bytes) -> tuple[int, int] | None:
    """The width and height an image file says it has, without opening the picture itself. None if it
    isn't an image Pillow knows (an SVG, or no image at all)."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Image.DecompressionBombError:
        return MAX_IMAGE_PIXELS, MAX_IMAGE_PIXELS
    except Exception:  # noqa: BLE001 - Pillow's readers raise all kinds of errors for broken files
        return None


def _draw_svg(data: bytes, until: float = math.inf) -> bytes | None:
    """An SVG (chart, diagram) as a PNG at twice its size, drawn in a process of its own (drawsvg.py). None
    if it can't be drawn, is too large, or takes longer than SVG_SECONDS."""
    seconds = min(SVG_SECONDS, until - time.monotonic())
    if seconds <= 0:
        return None
    try:
        done = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("drawsvg.py")),
                               str(MAX_IMAGE_PIXELS), str(MAX_IMAGE_BYTES)],
                              input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=seconds, check=False)
    except subprocess.TimeoutExpired:
        return None
    return done.stdout if done.returncode == 0 and done.stdout.startswith(b"\x89PNG") else None


def _store_image(data: bytes, folder: Path, n: int, until: float = math.inf) -> tuple[str, int, int] | None:
    """Save an image in a format the PDF layout can use: (file name, width, height) in pixels, or None
    for something that isn't a usable picture (too small, too large, or not an image at all)."""
    size = _dimensions(data)
    if size is not None and size[0] * size[1] > MAX_IMAGE_PIXELS:
        log.info("Image left out (too many pixels: %d x %d)", *size)
        return None
    if size is None:
        data = _draw_svg(data, until) if b"<svg" in data[:2000] else None
        if data is None:
            log.info("Image left out (format not supported)")
            return None
    try:
        pix = pymupdf.Pixmap(data)
        ext = "jpg" if data[:3] == b"\xff\xd8\xff" else "png"
        if ext == "png" and not data.startswith(b"\x89PNG"):  # GIF, WebP, ...: store as PNG
            if pix.colorspace and pix.colorspace.n > 3:  # CMYK
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            data = pix.tobytes("png")
    except Exception:  # noqa: BLE001 - MuPDF raises its own error classes for unreadable images
        try:  # WebP, AVIF: MuPDF can't read them, Pillow can
            with Image.open(io.BytesIO(data)) as im:
                im.seek(0)  # the first frame of an animation
                photo = im.mode not in ("RGBA", "LA", "P")
                im = im.convert("RGB" if photo else "RGBA")
                out = io.BytesIO()
                im.save(out, "JPEG" if photo else "PNG", quality=88)
            ext, data = ("jpg" if photo else "png"), out.getvalue()
            pix = pymupdf.Pixmap(data)
        except Exception:  # noqa: BLE001
            log.info("Image left out (format not supported: %r)", data[:16])
            return None
    if pix.width < MIN_IMAGE_PX or pix.height < MIN_IMAGE_PX:
        return None
    name = f"{n:02d}.{ext}"
    (folder / name).write_bytes(data)
    return name, pix.width, pix.height


def _img_tag(name: str, width: int, height: int, alt: str = "") -> str:
    # Small images keep their own size (scaled from CSS pixels), large ones fill the column, and tall
    # ones are made small enough to fit on a page: one that doesn't fit can't be laid out at all.
    column = PAGE_W - 2 * MARGIN
    w = round(min(column, width * 0.75, MAX_IMAGE_H * width / height))
    return f'<img src="{name}" alt="{htmllib.escape(alt)}" style="width:{w}pt">'


def _origin(url: str) -> str:
    """Just the site of an address (https://example.com/), as browsers send to other sites."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/"


def save_images(page: Page, fetcher: Fetcher, folder: Path, room: Room | None = None) -> str:
    """Download the article's images into `folder` and point the article at them. Ads, trackers,
    icons and repeats are left out. Returns the article HTML to lay out. StorageFull if they don't fit
    in `room`."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    doc = lxml.html.document_fromstring(page.body)
    body = doc.body if doc.body is not None else doc
    seen: dict[str, tuple[str, int, int] | None] = {}  # image address -> stored file
    hashes: set[str] = set()
    n = 0

    def fetch(src: str) -> tuple[str, int, int] | None:
        nonlocal n
        if src in seen:
            return None  # the same picture twice (e.g. once lazy, once in <noscript>)
        seen[src] = None
        if _junk_image(src) or n >= MAX_IMAGES:
            return None
        try:
            data, _, _ = fetcher.get(src, "image/png,image/jpeg,image/gif,image/svg+xml;q=0.9,image/*;q=0.5",
                                         MAX_IMAGE_BYTES, referer=_origin(page.url))
        except FetchError as e:
            log.info("Image left out (%s): %s", e, src[:200])
            return None
        digest = hashlib.sha256(data).hexdigest()
        if digest in hashes:
            return None
        stored = _store_image(data, folder, n, fetcher.until)
        if stored:
            if room is not None:
                room.take((folder / stored[0]).stat().st_size)
            hashes.add(digest)
            n += 1
            seen[src] = stored
        return stored

    for img in list(body.iter("img")):
        src = urljoin(page.url, img.get("src") or "")
        stored = fetch(src) if src.startswith("http") else None
        if stored is None:
            img.drop_tree()
            continue
        name, width, height = stored
        new = lxml.html.fragment_fromstring(_img_tag(name, width, height, img.get("alt") or ""))
        img.getparent().replace(img, new)
        # An image's title (as trafilatura gives it) or alt text often is its caption.
        caption = (img.get("title") or "").strip()
        if caption:
            new.addnext(lxml.html.fragment_fromstring(f'<p class="caption">{htmllib.escape(caption)}</p>'))

    html = "".join(lxml.html.tostring(child, encoding="unicode") for child in body)
    # A page whose article has no pictures of its own: show the page's lead image, unless it is a logo.
    if n == 0 and page.lead_image and "logo" not in page.lead_image.lower():
        lead = fetch(urljoin(page.url, page.lead_image))
        if lead and lead[1] >= MIN_LEAD_IMAGE_PX:
            html = _img_tag(*lead) + html
        elif lead:
            (folder / lead[0]).unlink(missing_ok=True)
    return html


# ---------- the reading PDF ----------

def _byline(page: Page, saved: str) -> tuple[str, str]:
    published = ""
    if page.published:
        try:
            published = date.fromisoformat(page.published[:10]).strftime("%-d %B %Y")
        except ValueError:
            published = page.published
    who = ", ".join(page.authors)
    byline = " · ".join(htmllib.escape(x) for x in (who, page.site or "", published) if x)
    try:
        saved = date.fromisoformat(saved[:10]).strftime("%-d %B %Y")
    except ValueError:
        pass
    # A sentence, so the parser keeps it as text (it drops short labels without punctuation).
    source = f"Saved on {htmllib.escape(saved)} from {htmllib.escape(page.canonical_url or page.url)}"
    return byline, source


def _demote_long_headings(body: str) -> str:
    """A "heading" of more than 14 words is a standfirst or subtitle, not a section: print it as a
    bold lead paragraph, so it doesn't become a section title."""
    def fix(m):
        words = len(re.sub(r"<[^>]+>", " ", m.group(2)).split())
        return f'<p class="lead"><b>{m.group(2)}</b></p>' if words > 14 else m.group(0)
    return re.sub(r"<h([1-6])[^>]*>(.*?)</h\1>", fix, body, flags=re.DOTALL | re.IGNORECASE)


def _first_h1(body: str, title: str) -> str:
    """Drop the article's own <h1> when it repeats the title (we print the title ourselves)."""
    m = re.match(r"\s*<h1[^>]*>(.*?)</h1>", body, re.DOTALL | re.IGNORECASE)
    if m and re.sub(r"\W+", "", lxml.html.fromstring(f"<div>{m.group(1)}</div>").text_content().lower()) \
            == re.sub(r"\W+", "", title.lower()):
        return body[m.end():]
    return body


def _outline_levels(toc: list[list]) -> list[list]:
    """Make heading levels a valid PDF outline: start at 1 and never go more than one level
    deeper than the heading before (pages often skip from <h2> to <h4>)."""
    top = min(h[0] for h in toc)
    out, prev = [], 0
    for level, text, page_no in toc:
        prev = min(level - top + 1, prev + 1)
        out.append([prev, text, page_no])
    return out


def _check_time(until: float) -> None:
    if time.monotonic() >= until:
        raise ValueError("This page took too long to lay out as a PDF")


def _lay_out(html: str, images: Path, until: float = math.inf) -> tuple[bytes, list[list]] | None:
    """The HTML as a PDF, with its headings as [level, text, page number]; None if it ran past
    MAX_PDF_PAGES, which happens when something in it doesn't fit on a page. ValueError after `until`."""
    story = pymupdf.Story(html=html, user_css=CSS, archive=pymupdf.Archive(str(images)))
    headings: list[list] = []
    page_no = 0

    def heading(pos):
        if pos.heading and pos.open_close & 1 and pos.text.strip():
            headings.append([pos.heading, pos.text.strip(), page_no + 1])

    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    more = True
    while more:
        if page_no >= MAX_PDF_PAGES:
            return None
        _check_time(until)
        device = writer.begin_page(pymupdf.Rect(0, 0, PAGE_W, PAGE_H))
        more, _ = story.place(pymupdf.Rect(MARGIN, MARGIN, PAGE_W - MARGIN, PAGE_H - MARGIN))
        story.element_positions(heading, {})
        story.draw(device)
        writer.end_page()
        page_no += 1
    writer.close()
    return buf.getvalue(), headings


def _table_fits(table, images: Path, until: float = math.inf) -> bool:
    """Whether a table can be laid out with all of it on the page. MuPDF lets a table that is too wide
    run off the page, and can't split a row over two pages: a row taller than a page never gets placed."""
    html = lxml.html.tostring(table, encoding="unicode", with_tail=False)
    story = pymupdf.Story(html=html, user_css=CSS, archive=pymupdf.Archive(str(images)))
    device = pymupdf.DocumentWriter(io.BytesIO()).begin_page(pymupdf.Rect(0, 0, PAGE_W, PAGE_H))
    for _ in range(MAX_PDF_PAGES):
        _check_time(until)
        more, filled = story.place(pymupdf.Rect(MARGIN, MARGIN, PAGE_W - MARGIN, PAGE_H - MARGIN))
        if pymupdf.Rect(filled).x1 > PAGE_W - MARGIN + 1:
            return False
        if not more:
            return True
        story.draw(device)
    return False


def _fit_tables(html: str, images: Path, until: float = math.inf) -> str:
    """Make every table fit on the page: in smaller print if that is enough, and otherwise written
    out as text, row by row, each cell after the header of its column."""
    if "<table" not in html:
        return html
    doc = lxml.html.document_fromstring(html)
    for table in doc.xpath("//table[not(ancestor::table)]"):
        if _table_fits(table, images, until):
            continue
        table.set("class", "small")
        if _table_fits(table, images, until):
            continue
        rows = [[cell for cell in row if cell.tag in ("td", "th")]
                for row in table.iter("tr") if next(row.iterancestors("table")) is table]
        rows = [row for row in rows if row]
        headers = []
        if len(rows) > 1 and all(cell.tag == "th" for cell in rows[0]):
            headers = [" ".join(cell.text_content().split()) for cell in rows.pop(0)]
        flat = lxml.html.Element("div")
        for row in rows:
            for i, cell in enumerate(row):
                if not cell.text_content().strip() and cell.find(".//img") is None:
                    continue
                if i < len(headers) and headers[i]:
                    label = lxml.html.Element("b")
                    label.text, label.tail = f"{headers[i]}:", f" {cell.text or ''}"
                    cell.text = None
                    cell.insert(0, label)
                cell.tag, cell.tail = "div", None
                cell.attrib.clear()
                flat.append(cell)
            if len(flat):
                flat[-1].set("style", "margin-bottom:9pt")  # a gap between the rows
        flat.tail = table.tail
        table.getparent().replace(table, flat)
    return "".join(lxml.html.tostring(child, encoding="unicode") for child in doc.body)


def render_pdf(page: Page, body_html: str, images: Path, saved: str) -> bytes:
    """Lay out the cleaned article as a PDF. Its headings become the PDF outline, which the
    parser turns into the article's sections."""
    byline, source = _byline(page, saved)
    html = (f"<h1>{htmllib.escape(page.title)}</h1>"
            + (f'<p class="byline">{byline}</p>' if byline else "")
            + f'<p class="source">{source}</p>'
            + _demote_long_headings(_first_h1(body_html, page.title)))
    html = EMOJI.sub("", html)
    images.mkdir(parents=True, exist_ok=True)
    until = time.monotonic() + LAYOUT_SECONDS
    laid_out = _lay_out(_fit_tables(html, images, until), images, until)
    if laid_out is None:
        raise ValueError(f"This page could not be laid out as a PDF (it ran past {MAX_PDF_PAGES} pages)")
    pdf, headings = laid_out

    doc = pymupdf.open("pdf", pdf)
    toc = headings[1:]  # the first one is the title
    if toc:
        doc.set_toc(_outline_levels(toc))
    doc.set_metadata({"title": page.title, "author": "; ".join(page.authors), "subject": page.url,
                      "creator": "Article Library (saved web page)"})
    return doc.tobytes(garbage=3, deflate=True)


# ---------- saving into a library ----------

def drop_old_captures(conn: db.Connection, days: int = KEEP_CAPTURE_DAYS) -> int:
    """Remove the captured page (page.html) of pages saved more than `days` ago; the PDF, images and
    details stay. Returns how many."""
    from datetime import UTC, datetime, timedelta

    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    n = 0
    for row in conn.execute("""SELECT web_id FROM articles WHERE source_type = 'web' AND status = 'ready'
                               AND web_id IS NOT NULL AND added_at < ?""", (cutoff,)):
        raw = web_dir(conn, row["web_id"]) / "page.html"
        if raw.exists():
            raw.unlink()
            n += 1
    return n


def web_dir(conn: db.Connection, web_id: str) -> Path:
    return conn.library / "web" / web_id


def pdf_path(conn: db.Connection, sha256: str) -> Path:
    return conn.library / "pdfs" / f"{sha256}.pdf"  # as ingest.pdf_path


def add(conn: db.Connection, url: str, html: str | None = None) -> int:
    """Add a web page to the library, to be saved by the ingest worker. `html` is the page as the
    user's browser shows it; without it, the server fetches the page itself."""
    url = check_url(url)
    if html is not None and len(html.encode()) > MAX_PAGE_BYTES:
        raise ValueError(f"The page is larger than {MAX_PAGE_BYTES // 1_000_000} MB")
    if html is None:
        parts = urlsplit(url)
        try:
            _check_host(parts.hostname, parts.port or 443)
        except FetchError as e:
            if "not a public" in str(e):
                raise ValueError(str(e)) from None  # can't find it now: the worker reports it (or it works then)
    if html is not None and (retry := _failed_entry(conn, url)):
        folder = web_dir(conn, retry["web_id"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "page.html").write_text(html, encoding="utf-8")
        conn.execute("UPDATE articles SET status = 'queued', error = NULL, updated_at = ? WHERE id = ?",
                     (db.now(), retry["id"]))
        conn.commit()
        return retry["id"]
    web_id = uuid.uuid4().hex
    folder = web_dir(conn, web_id)
    folder.mkdir(parents=True)
    if html is not None:
        (folder / "page.html").write_text(html, encoding="utf-8")
    parts = urlsplit(url)
    cur = conn.execute(
        """INSERT INTO articles(sha256, source_type, web_id, url, title, status, added_at, updated_at)
           VALUES (?, 'web', ?, ?, ?, 'queued', ?, ?)""",
        (f"web:{web_id}", web_id, url, f"{parts.hostname}{parts.path}", db.now(), db.now()),
    )
    conn.commit()
    return cur.lastrowid


def _failed_entry(conn: db.Connection, url: str):
    """An earlier attempt to save this page that failed (e.g. the site refused the server), so that
    sending the page from the browser completes that entry instead of adding a second one."""
    key = normalize_url(url)
    for row in conn.execute("""SELECT id, web_id, url FROM articles
                               WHERE source_type = 'web' AND status = 'error' AND sha256 LIKE 'web:%'"""):
        if normalize_url(row["url"]) == key:
            return row
    return None


def capture(conn: db.Connection, article_id: int, room: Room | None = None) -> None:
    """Fetch (if needed), clean and lay out a web page; stores the PDF and what was read from the page.
    A link to a PDF file simply adds that PDF. StorageFull if there isn't enough `room` for all of it."""
    room = room or Room([], None)
    art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    folder = web_dir(conn, art["web_id"])
    folder.mkdir(parents=True, exist_ok=True)
    raw_path = folder / "page.html"
    url = art["url"]
    with Fetcher() as fetcher:
        if not raw_path.exists():
            data, url, ctype = fetcher.get(url, "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
                                           MAX_PAGE_BYTES)
            if data.startswith(b"%PDF"):
                room.take(len(data))
                _became_pdf(conn, art, data, url)
                return
            if "html" not in ctype and "xml" not in ctype and not data.lstrip()[:1] == b"<":
                raise FetchError(f"That address is not a web page ({ctype.split(';')[0] or 'unknown type'})")
            data = _decode(data, ctype).encode("utf-8", "replace")  # can be three times as large as what was sent
            if len(data) > MAX_PAGE_BYTES:
                raise ValueError(f"The page is larger than {MAX_PAGE_BYTES // 1_000_000} MB")
            room.take(len(data))
            raw_path.write_bytes(data)
        page = extract(raw_path.read_bytes(), url)
        try:
            body = save_images(page, fetcher, folder / "images", room)
            pdf = render_pdf(page, body, folder / "images", (art["added_at"] or db.now())[:10])
            room.take(len(pdf))
        except StorageFull:
            shutil.rmtree(folder / "images", ignore_errors=True)
            raise
    sha = hashlib.sha256(pdf).hexdigest()
    path = pdf_path(conn, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pdf)
    meta = {k: v for k, v in asdict(page).items() if k != "body"}
    (folder / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    old = art["sha256"]
    conn.execute(
        "UPDATE articles SET sha256 = ?, url = ?, canonical_url = ?, published = ? WHERE id = ?",
        (sha, url, normalize_url(page.canonical_url or url), page.published, article_id),
    )
    conn.commit()
    if old != sha and not old.startswith("web:"):
        pdf_path(conn, old).unlink(missing_ok=True)


def _became_pdf(conn: db.Connection, art, data: bytes, url: str) -> None:
    """The address was a PDF file: the article becomes an ordinary PDF article."""
    sha = hashlib.sha256(data).hexdigest()
    same = conn.execute("SELECT id, title FROM articles WHERE sha256 = ?", (sha,)).fetchone()
    if same:
        raise ValueError(f"This PDF is already in your library: “{same['title']}”")
    path = pdf_path(conn, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    name = Path(urlsplit(url).path).name or "download.pdf"
    conn.execute(
        """UPDATE articles SET sha256 = ?, source_type = 'pdf', web_id = NULL, filename = ?, title = ?,
                  url = ?, canonical_url = ? WHERE id = ?""",
        (sha, name, re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE), url, normalize_url(url), art["id"]),
    )
    conn.commit()
    shutil.rmtree(web_dir(conn, art["web_id"]), ignore_errors=True)


def metadata(conn: db.Connection, art) -> dict:
    """Article details from what was read from the page (as build_metadata gives them for a PDF)."""
    meta = json.loads((web_dir(conn, art["web_id"]) / "meta.json").read_text())
    published = meta.get("published") or ""
    result = {
        "title": meta["title"], "authors": meta.get("authors") or [],
        "year": int(published[:4]) if published[:4].isdigit() else None,
        "journal": meta.get("site"), "doi": meta.get("doi"), "arxiv_id": None,
        "abstract": meta.get("description") or "",
    }
    if result["doi"] and config.ONLINE_METADATA:  # e.g. a journal's page of an article
        from .metadata import crossref_lookup

        try:
            online = crossref_lookup(result["doi"])
        except (httpx.HTTPError, KeyError, ValueError):
            online = {}
        for key in ("title", "authors", "year", "journal"):
            if online.get(key):
                result[key] = online[key]
    return result


def delete_files(conn: db.Connection, web_id: str | None) -> None:
    if web_id:
        shutil.rmtree(web_dir(conn, web_id), ignore_errors=True)
