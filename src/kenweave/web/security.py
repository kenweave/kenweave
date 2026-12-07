"""Browser safety for the web app. The app has no login, so these checks are the defence.

While an SSH tunnel is open, any web page in the same browser can send a request to
127.0.0.1:8090. The checks stop this:

- The Host check stops DNS rebinding (a page that makes its own name point to 127.0.0.1).
- The Origin check stops a form on another site from posting to the app.
- The CSRF token is a second barrier for the same attack.
"""

import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable
from functools import wraps

from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..settings import setting

DEFAULT_HOSTS = ("127.0.0.1:8090", "localhost:8090")
# The largest upload (a .vcf file). The limit is a little above the 5 MB of the file.
MAX_BODY = 6 * 1024 * 1024
COOKIE = "people_csrf"
FIELD = "csrf_token"

# script-src 'self' lets only the theme script of the app run (static/design/theme.js).
# Inline scripts and inline styles stay blocked.
CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; img-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "content-security-policy": CSP,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    # Not "no-referrer": with that policy a browser sends "Origin: null" on each form POST,
    # and the Origin check refuses all forms. "same-origin" sends the real Origin only to
    # this app, and a cross-site POST still gets "Origin: null".
    "referrer-policy": "same-origin",
    "cache-control": "no-store",
}


def allowed_hosts() -> tuple[str, ...]:
    env = setting("KENWEAVE_UI_ALLOWED_HOSTS", "PEOPLE_UI_ALLOWED_HOSTS")
    if env:
        return tuple(h.strip().lower() for h in env.split(",") if h.strip())
    return DEFAULT_HOSTS


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope["headers"]:
        if key == name:
            return value.decode("latin-1")
    return None


class SecurityMiddleware:
    """Check Host on each request, Origin on each POST, and add the response headers."""

    def __init__(self, app: ASGIApp, hosts: tuple[str, ...]):
        self.app = app
        self.hosts = tuple(h.lower() for h in hosts)
        self.origins = tuple(f"http://{h}" for h in self.hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = self._refusal(scope)
        if refusal is not None:
            await self._send(refusal, scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v) for k, v in message["headers"] if k.decode().lower() not in HEADERS
                ]
                headers += [(k.encode(), v.encode()) for k, v in HEADERS.items()]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def _refusal(self, scope: Scope) -> Response | None:
        host = (_header(scope, b"host") or "").lower()
        if host not in self.hosts:
            return PlainTextResponse("Host not allowed.", status_code=400)
        if scope["method"] == "POST":
            origin = (_header(scope, b"origin") or "").lower()
            if origin not in self.origins:
                return PlainTextResponse("Origin not allowed.", status_code=403)
            if (_header(scope, b"sec-fetch-site") or "same-origin") not in (
                "same-origin",
                "none",
            ):
                return PlainTextResponse("Cross-site request refused.", status_code=403)
        return None

    async def _send(self, response: Response, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": message["headers"]
                    + [(k.encode(), v.encode()) for k, v in HEADERS.items()],
                }
            await send(message)

        await response(scope, receive, send_with_headers)


class Csrf:
    """A token is an HMAC of the cookie value. The secret lives in memory until restart."""

    def __init__(self, secret: bytes | None = None):
        self.secret = secret or secrets.token_bytes(32)

    def token_for(self, cookie: str) -> str:
        return hmac.new(self.secret, cookie.encode(), hashlib.sha256).hexdigest()

    def valid(self, cookie: str | None, token: str | None) -> bool:
        if not cookie or not token:
            return False
        return hmac.compare_digest(self.token_for(cookie), token)


Handler = Callable[[Request], Awaitable[Response]]


def csrf_protected(csrf: Csrf) -> Callable[[Handler], Handler]:
    """Wrap a POST handler. The wrapper reads the form once and refuses a bad token.

    The form is saved in `request.state.form`, so the handler does not parse it again.
    """

    def decorate(handler: Handler) -> Handler:
        @wraps(handler)
        async def wrapper(request: Request) -> Response:
            length = request.headers.get("content-length", "0")
            if length.isdigit() and int(length) > MAX_BODY:
                return PlainTextResponse("The upload is too large.", status_code=413)
            form = await request.form()
            if not csrf.valid(request.cookies.get(COOKIE), form.get(FIELD)):  # type: ignore[arg-type]
                return PlainTextResponse(
                    "Invalid or missing form token. Reload the page.", status_code=403
                )
            request.state.form = form
            return await handler(request)

        wrapper.requires_csrf = True  # type: ignore[attr-defined]
        return wrapper

    return decorate
