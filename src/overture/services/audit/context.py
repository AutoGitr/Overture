"""What every audit comparison works with, and how it reports a finding."""

lazy from collections.abc import Awaitable
lazy from dataclasses import dataclass

lazy from overture.db.session import Database
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.identity import ServerCopy, resolve_owners
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.phash import hamming_distance, same_image
lazy from overture.ws.events import EventPublisher

#: Why a title or season is not compared: no compared server is known to hold it.
NO_SERVER_COPY = "Could not resolve media-server item ID"


@dataclass(slots=True, frozen=True)
class AuditContext:
    """Collaborator container for audit execution."""

    provider_registry: ProviderRegistry
    asset_storage: AssetStorage
    local_assets: LocalAssets
    image_workers: ImageWorkers
    server_copies: ServerCopies
    database: Database
    collection_art: CollectionArtService
    theme_handler: DownloadThemeHandler
    publisher: EventPublisher
    #: The database's numbers of the servers a run compares with, those that
    #: answered when it started; every configured server when ``None``.
    servers: frozenset[int] | None = None

    def compared(self, provider: Provider) -> bool:
        """Return whether the run compares *provider*'s server."""
        return self.servers is None or provider.server_id in self.servers

    async def owners(self, item_id: int, season_id: int | None) -> list[ServerCopy]:
        """Return each compared server's ID of a title, or of one of its seasons."""
        return [
            owner
            for owner in await resolve_owners(
                item_id,
                season_id,
                database=self.database,
                provider_registry=self.provider_registry,
            )
            if self.compared(owner.provider)
        ]


def for_server(result: AuditResult, provider: Provider) -> AuditResult:
    """*result*, about the copy on *provider*'s server."""
    return result.model_copy(
        update={"server_id": provider.server_id, "server": provider.server.title}
    )


async def on_server(
    result: AuditResult, comparison: Awaitable[list[AuditResult]]
) -> list[AuditResult]:
    """Await one server's *comparison*, begun as *result*.

    A server that fails is an error of its own, never a missing asset, and
    leaves what the other servers show.
    """
    compared = await attempt(f"Comparing with {result.server}", comparison)
    if isinstance(compared, Failure):
        return [finding(result, AuditStatus.ERROR, compared.reason)]
    return compared


def finding(
    result: AuditResult, status: AuditStatus, reason: str, **fields: object
) -> AuditResult:
    """Return *result* with what the audit found, and why."""
    return result.model_copy(update={"status": status, "reason": reason, **fields})


def image_finding(result: AuditResult, expected: str, shown: str) -> AuditResult:
    """What comparing a copy's image with the one expected there found.

    The distance is the finding's ``hamming``, so its reason does not repeat it.
    """
    if same_image(expected, shown):
        return finding(
            result, AuditStatus.PHASH_MATCH, "The server shows this image", hamming=0
        )
    distance = hamming_distance(expected, shown)
    return finding(
        result,
        AuditStatus.PHASH_MISMATCH,
        "The server shows another image",
        hamming=distance,
    )
