"""How browsers and API clients present their credentials to Overture."""

lazy import secrets

#: The cookie holding a browser's opaque session token.
SESSION_COOKIE = "overture_token"
#: The double-submit cookie a browser echoes in :data:`CSRF_HEADER`.
CSRF_COOKIE = "overture_csrf"
CSRF_HEADER = "X-CSRF-Token"
#: The header an API client sends its key in.
API_KEY_HEADER = "X-Api-Key"

LOGIN_PATH = "/login"
SIGNED_OUT_PATH = f"{LOGIN_PATH}?autologin=0"
"""Where a browser lands signed out, without an automatic SSO sign-in."""


def new_csrf_token() -> str:
    """Return a high-entropy CSRF token suitable for the double-submit cookie."""
    return secrets.token_urlsafe(32)
