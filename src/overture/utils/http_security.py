"""HTTP and WebSocket hardening helpers."""

lazy import secrets
lazy from collections.abc import Awaitable, Callable

lazy from fastapi import Request
lazy from starlette.responses import JSONResponse, Response

lazy from ..config import API_PREFIX, Settings, normalise_origin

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


def add_security_headers(response: Response, *, app_config: Settings) -> Response:
    """Apply browser security policy to every HTTP response."""
    headers = response.headers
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
    return response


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
    if path.startswith(f"{BUILD_ASSETS_PATH}/") and status_code == 200:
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


async def security_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
    *,
    app_config: Settings,
) -> Response:
    """Apply CSRF validation and the browser security policy."""
    rejection = (
        refuse_cross_site(request, app_config)
        if app_config.AUTH_MODE == "none"
        else validate_mutating_request(request)
    )
    response = rejection if rejection is not None else await call_next(request)
    if (
        cache := frontend_cache_policy(request.url.path, response.status_code)
    ) is not None:
        response.headers.setdefault("Cache-Control", cache)
    if request.url.path.startswith(f"{API_PREFIX}/auth/"):
        response.headers["Cache-Control"] = "no-store"
        if request.url.path.startswith(f"{API_PREFIX}/auth/oidc/"):
            response.headers["Referrer-Policy"] = "no-referrer"
    return add_security_headers(response, app_config=app_config)
