"""What audits and their fixes work with in tests."""

lazy from pathlib import Path
lazy from typing import Any, Protocol

lazy import httpx2

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    StaticImages,
    make_local_assets,
    make_server_copies,
    unused,
)


class MakeContext(Protocol):
    """Build an audit's context around one media server's *provider*."""

    def __call__(
        self,
        provider: object = None,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        image_cache: ImageCache | None = None,
        copies: ServerCopies | None = None,
        publisher: EventPublisher | None = None,
    ) -> AuditContext: ...


def make_audit_context(
    provider: Any = None,
    *,
    app_config: Settings,
    database: Database,
    config_dir: Path,
    image_workers: ImageWorkers,
    transport: httpx2.AsyncBaseTransport | None = None,
    image_cache: ImageCache | None = None,
    copies: ServerCopies | None = None,
    publisher: EventPublisher | None = None,
) -> AuditContext:
    """Compare with the server of *provider*, whose files *transport* sends."""
    registry = NoopProviderRegistry(provider)
    return AuditContext(
        provider_registry=registry,
        local_assets=make_local_assets(
            app_config=app_config, database=database, image_workers=image_workers
        ),
        server_copies=copies
        or make_server_copies(
            app_config=app_config,
            images=StaticImages(
                httpx2.AsyncClient(transport=transport or serving(None)), registry
            ),
            config_dir=config_dir,
            image_workers=image_workers,
            image_cache=image_cache,
        ),
        database=database,
        collection_art=unused(CollectionArtService),
        theme_handler=unused(DownloadThemeHandler),
        publisher=publisher or NullEventPublisher(),
    )


def serving(content: bytes | None) -> RecordingMockTransport:
    """Answer every request with *content*, or as missing without any."""
    return RecordingMockTransport(
        lambda _request: (
            httpx2.Response(404)
            if content is None
            else httpx2.Response(
                200, content=content, headers={"Content-Type": "image/jpeg"}
            )
        )
    )
