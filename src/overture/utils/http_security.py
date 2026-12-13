"""HTTP and WebSocket hardening helpers."""

lazy import secrets
lazy from http import HTTPStatus

lazy from fastapi import Request
lazy from starlette.datastructures import MutableHeaders
lazy from starlette.responses import JSONResponse, Response
lazy from starlette.types import ASGIApp, Message, Receive, Scope, Send

lazy from overture.config import API_PREFIX, Settings, normalise_origin

SESSION_COOKIE = "overture_token"
CSRF_COOKIE = "overture_csrf"
CSRF_HEADER = "X-CSRF-Token"
API_KEY_HEADER = "X-Api-Key"

LOGIN_PATH = "/login"
SIGNED_OUT_PATH = f"{LOGIN_PATH}?autologin=0"
"""Where a browser lands signed out, without an automatic SSO sign-in."""

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CSRF_EXEMPT_PATHS = frozenset({f"{API_PREFIX}/auth/login"})

_CSP_DIRECTIVES = (
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "frame-src https://www.youtube-nocookie.com",
    "form-action 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self'",
    "img-src 'self' data: blob: http: https:",
    "media-src 'self' blob:",
    "connect-src 'self'",
)
_CONTENT_SECURITY_POLICY = "; ".join(_CSP_DIRECTIVES)


def new_csrf_token() -> str:
    """Return a high-entropy CSRF token suitable for the double-submit cookie."""
    return secrets.token_urlsafe(32)


def _apply_security_headers(headers: MutableHeaders, *, app_config: Settings) -> None:
    """Apply the browser security policy, keeping any a response set itself."""
    headers.setdefault("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault(
        "Permissions-Policy",
        "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
    )
    if app_config.secure_cookies:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")


#: The build's files, named by their contents, so a new build never reuses a name.
BUILD_ASSETS_PATH = "/assets"


def is_backend_path(path: str) -> bool:
    """Whether *path* belongs to the API or the WebSocket, not the frontend."""
    first_segment = path.strip("/").split("/", 1)[0].lower()
    return first_segment in {API_PREFIX.strip("/").lower(), "ws"}


def frontend_cache_policy(path: str, status_code: int) -> str | None:
    """How long a browser may keep a frontend file at *path*; ``None`` for the API.

    A build's own files are kept for good. Everything else the frontend
    serves, the page above all, is checked on every load: a page kept from
    before an update would ask for files the update removed.
    """
    if is_backend_path(path):
        return None
    if path.startswith(f"{BUILD_ASSETS_PATH}/") and status_code == HTTPStatus.OK:
        return "public, max-age=31536000, immutable"
    return "no-cache"


def origin_allowed(
    *, origin: str, host: str, scheme: str, app_config: Settings
) -> bool:
    """Validate a browser request's origin without trusting proxy headers."""
    if not origin:
        return False
    expected = app_config.APP_URL
    if not expected:
        http_scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
        if not http_scheme or not host:
            return False
        expected = normalise_origin(f"{http_scheme}://{host}")
    return bool(expected) and normalise_origin(origin) == expected


def validate_mutating_request(request: Request) -> Response | None:
    """Return a rejection response for CSRF-invalid mutating requests, else None."""
    if request.method.upper() not in MUTATING_METHODS:
        return None
    if request.url.path in _CSRF_EXEMPT_PATHS:
        return None
    # CSRF rides on the browser's session cookie; a request without one is
    # authenticated by its API key alone, which another site cannot supply.
    if API_KEY_HEADER in request.headers and SESSION_COOKIE not in request.cookies:
        return None
    cookie_token = request.cookies.get(CSRF_COOKIE, "")
    header_token = request.headers.get(CSRF_HEADER, "")
    if (
        not cookie_token
        or not header_token
        or not secrets.compare_digest(cookie_token, header_token)
    ):
        return JSONResponse({"detail": "Invalid CSRF token"}, status_code=403)
    return None


def refuse_cross_site(request: Request, app_config: Settings) -> Response | None:
    """Return a rejection for a mutating request another site's page sent.

    Without sign-in there is no session for a CSRF token to ride on, so the
    page's origin, which a browser sends with every such request over plain
    HTTP too, decides. A request a script sends carries none and goes through.
    """
    if request.method.upper() not in MUTATING_METHODS:
        return None
    origin = request.headers.get("origin")
    if origin is None or origin_allowed(
        origin=origin,
        host=request.headers.get("host", ""),
        scheme=request.url.scheme,
        app_config=app_config,
    ):
        return None
    return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)


class CsrfProtection:
    """ASGI middleware: refuse a write another site's page could have sent.

    Signed in, a write carries the CSRF token its session cookie pairs with;
    without sign-in, the page's origin decides.
    """

    def __init__(self, app: ASGIApp, *, app_config: Settings) -> None:
        self.app = app
        self._app_config = app_config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a refused write with 403, and pass every other request on."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        rejection = (
            refuse_cross_site(request, self._app_config)
            if self._app_config.AUTH_MODE == "none"
            else validate_mutating_request(request)
        )
        if rejection is None:
            await self.app(scope, receive, send)
        else:
            await rejection(scope, receive, send)


class BrowserPolicy:
    """ASGI middleware: the security and caching headers of every HTTP response.

    It sits outermost, so the answers other middleware send themselves, such
    as a refused write or an unhandled error's 500, carry them too.
    """

    def __init__(self, app: ASGIApp, *, app_config: Settings) -> None:
        self.app = app
        self._app_config = app_config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Add the headers as the response starts."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Read before the app runs, which updates the scope as it routes.
        path: str = scope["path"]

        async def send_with_policy(message: Message) -> None:
            if message["type"] == "http.response.start":
                self._apply(MutableHeaders(scope=message), path, message["status"])
            await send(message)

        await self.app(scope, receive, send_with_policy)

    def _apply(self, headers: MutableHeaders, path: str, status: int) -> None:
        if (cache := frontend_cache_policy(path, status)) is not None:
            headers.setdefault("Cache-Control", cache)
        if path.startswith(f"{API_PREFIX}/auth/"):
            headers["Cache-Control"] = "no-store"
            if path.startswith(f"{API_PREFIX}/auth/oidc/"):
                headers["Referrer-Policy"] = "no-referrer"
        _apply_security_headers(headers, app_config=self._app_config)
