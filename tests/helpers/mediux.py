"""A Mediux that answers from what a test gives it, over the real client."""

lazy from collections import Counter
lazy from collections.abc import Mapping
lazy from typing import Any

lazy import httpx2

lazy from overture.integrations.http import RequestLimiter
lazy from overture.integrations.mediux import MediuxClient
lazy from tests.helpers.http_mock import mock_client_factory

ORIGINALS = "https://img.mediux.io/assets/original"


def image_id(number: int) -> str:
    """The ID of a made-up image."""
    return f"00000000-0000-4000-8000-{number:012d}"


def image_url(number: int) -> str:
    """The link Overture saves for a made-up image."""
    return f"{ORIGINALS}/{image_id(number)}.jpg"


def image(
    number: int,
    *,
    size: tuple[int, int] = (1000, 1500),
    language: str | None = "en",
    extension: str = "jpg",
) -> dict[str, Any]:
    """An image as a Set's slot holds it."""
    return {
        "id": image_id(number),
        "extension": extension,
        "language": language,
        "width": size[0],
        "height": size[1],
    }


def asset(
    number: int,
    *,
    in_set: tuple[str, int] | None = None,
    creator: str = "maker",
    **options: Any,
) -> dict[str, Any]:
    """An image as a title lists it."""
    return {
        **image(number, **options),
        "set": {"kind": in_set[0], "id": in_set[1]} if in_set else None,
        "creator": {"username": creator},
    }


def set_row(
    set_id: int, *, downloads: int = 0, language: str | None = "en", **extra: Any
) -> dict[str, Any]:
    """A Set as a title lists it; *extra* adds its contents."""
    return {
        "id": set_id,
        "title": f"Set #{set_id}",
        "creator": {"username": "maker"},
        "language": language,
        "downloadCount": downloads,
        **extra,
    }


def set_title(
    mediux_id: int,
    *,
    poster: dict[str, Any] | None = None,
    backdrop: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """A title a Set holds art for."""
    return {
        "id": mediux_id,
        "title": "Title",
        "year": 1999,
        "poster": poster,
        "backdrop": backdrop,
        **extra,
    }


class FakeMediux:
    """Answers each path with its data, or a whole response; 404 for the rest."""

    def __init__(
        self, data: Mapping[str, object] | None = None, *, fresh_seconds: float = 300
    ) -> None:
        self.data: dict[str, object] = dict(data or {})
        self.requests: list[httpx2.Request] = []
        factory, self.transport = mock_client_factory(self._answer)
        self.client = MediuxClient(
            app_version="1.2.3",
            client_factory=factory,
            limiter=RequestLimiter(min_interval=0),
            fresh_seconds=fresh_seconds,
        )

    @property
    def asked(self) -> Counter[str]:
        """How often each path was asked."""
        return Counter(request.url.path for request in self.requests)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        match self.data.get(request.url.path):
            case None:
                return httpx2.Response(404, json={"error": {"code": "not_found"}})
            case int() as status:
                return httpx2.Response(status)
            case str() as location:
                return httpx2.Response(
                    302, headers={"Location": f"https://api.mediux.io{location}"}
                )
            case httpx2.Response() as response:
                return response
            case data:
                return httpx2.Response(200, json={"data": data})


def no_mediux() -> MediuxClient:
    """A Mediux with no art at all."""
    return FakeMediux().client
