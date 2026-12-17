"""Which origins a browser may send a request from."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.web.security import origin_allowed


@pytest.mark.parametrize(
    ("app_url", "origin", "host", "allowed"),
    [
        ("", "http://overture.test", "overture.test", True),
        ("", "http://evil.test", "overture.test", False),
        ("", "", "overture.test", False),
        ("", "http://overture.test", "", False),
        # Behind a proxy, the configured address decides rather than the request's.
        ("https://overture.test", "https://overture.test", "10.0.0.2:8080", True),
        ("https://overture.test", "http://10.0.0.2:8080", "10.0.0.2:8080", False),
    ],
)
def test_a_request_comes_from_the_address_overture_is_served_at(
    app_config: Settings, app_url: str, origin: str, host: str, *, allowed: bool
) -> None:
    config = app_config.model_copy(update={"APP_URL": app_url})
    assert (
        origin_allowed(origin=origin, host=host, scheme="ws", app_config=config)
        is allowed
    )
