"""What a request may cost before the library knows who sent it: how large it may be, and how often an
app may register itself or ask to connect. Sits in front of everything else (see server.py), so a
request that is refused here is never read into memory or stored."""

import asyncio

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import config, webauth, webpages
from .accounts import Throttle

KB, MB = 1_000, 1_000_000
MAX_BODY = 1 * MB  # everything that isn't listed below: forms, notes, highlights, Claude's tool calls
SMALL = {  # what strangers can reach
    "/login": 16 * KB, "/register": 8 * KB, "/authorize": 8 * KB, "/token": 16 * KB, "/revoke": 16 * KB,
}
# Files and whole web pages, only from someone who is signed in. (/api/capture checks its own token
# and size while reading, see capture.py.)
LARGE = {
    "/api/articles": (config.MAX_UPLOAD_MB + 5) * MB,  # Cloudflare stops at 100 MB
    "/api/web": webpages.MAX_PAGE_BYTES + 5 * MB,  # the page as JSON, with its quotes escaped
}
OWN_CHECK = {"/api/capture"}
MAX_QUERY = 8 * KB  # /authorize keeps what is in its address until the user has signed in

# Claude registers itself once for every new connection, from a few addresses for all its users. The limit for everyone together keeps the disk
# safe from someone with many addresses: 200 an hour of at most 8 KB, for the day they are kept.
HOUR = 3600
LIMITED = {"/register": "register", "/authorize": "authorize"}
NOT_COUNTED = {"/register": {"OPTIONS", "GET", "HEAD"}, "/authorize": {"OPTIONS"}}  # these store nothing


def new_throttle() -> Throttle:
    return Throttle(HOUR, {"register": 100, "register-all": 200, "authorize": 60, "authorize-all": 1000})


throttle = new_throttle()


def _signed_in(scope) -> bool:
    try:
        webauth.current_user(Request(scope))
        return True
    except HTTPException:
        return False


class RequestLimits:
    """ASGI middleware. Pure ASGI, as it has to act before anything reads the request's body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in OWN_CHECK:
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = dict(scope["headers"])

        if path in LIMITED and scope["method"] not in NOT_COUNTED[path]:
            if len(scope.get("query_string", b"")) > MAX_QUERY:
                return await _refuse(scope, receive, send, 414, "This address is too long")
            what = LIMITED[path]
            keys = (f"{what}:{webauth.client_network(Request(scope))}", f"{what}-all:")
            wait = throttle.take(*keys)
            if wait:
                return await _refuse(scope, receive, send, 429, "Too many requests. Try again later.",
                                     {"Retry-After": str(wait)})

        length = headers.get(b"content-length", b"")
        declared = int(length) if length.isdigit() else None
        limit = SMALL.get(path, MAX_BODY)
        if path in LARGE and (declared is None or declared > limit):
            if await asyncio.to_thread(_signed_in, scope):
                limit = LARGE[path]
            elif declared is not None and declared <= LARGE[path]:  # e.g. the session has expired
                return await _refuse(scope, receive, send, 401, "Please sign in")
        if declared is not None and declared > limit:
            return await _refuse(scope, receive, send, 413, "This is too large")

        # Without a (true) Content-Length the body is counted while it comes in.
        received, too_large, started = 0, False, False

        async def counted():
            nonlocal received, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    return {"type": "http.disconnect"}  # whoever reads the body stops here
            return message

        async def answer(message):
            nonlocal started
            if too_large and not started:
                return  # replaced by the refusal below
            started = True
            await send(message)

        try:
            await self.app(scope, counted, answer)
        except Exception:
            if not too_large or started:
                raise
        if too_large and not started:
            await _refuse(scope, receive, send, 413, "This is too large")


async def _refuse(scope, receive, send, status: int, message: str, headers: dict | None = None) -> None:
    # The rest of the body is not read, so the connection can't be used again.
    await JSONResponse({"detail": message}, status, {"Connection": "close", **(headers or {})})(scope, receive, send)
