"""What every audit comparison works with, and how it reports a finding."""

lazy from collections.abc import Awaitable, Callable, Iterable
lazy from dataclasses import dataclass

lazy from overture.db.session import Database
lazy from overture.domain import ArtType
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.audit import AuditResult, AuditStatus
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.identity import ServerCopy, resolve_owners
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.phash import hamming_distance, same_image
lazy from overture.ws.events import EventPublisher

#: Why a title or season is not compared: no compared server is known to hold it.
NO_SERVER_COPY = "Could not resolve media-server item ID"


@dataclass(slots=True, frozen=True, kw_only=True)
class AuditContext:
    """What audits and their fixes work with."""

    provider_registry: ProviderRegistry
    local_assets: LocalAssets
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


async def on_servers(
    result: AuditResult,
    copies: Iterable[ServerCopy],
    compare: Callable[[AuditResult, ServerCopy], Awaitable[list[AuditResult]]],
) -> list[AuditResult]:
    """*compare* each of *copies*, begun as *result* about that copy.

    A server that fails is an error of its own, never a missing asset, and
    leaves what the other servers show.
    """
    results: list[AuditResult] = []
    for copy in copies:
        server = copy.provider.server.title
        shown = result.model_copy(
            update={
                "server_id": copy.provider.server_id,
                "server": server,
                "server_item_id": copy.server_item_id,
            }
        )
        compared = await attempt(f"Comparing with {server}", compare(shown, copy))
        results += (
            [finding(shown, AuditStatus.ERROR, compared.reason)]
            if isinstance(compared, Failure)
            else compared
        )
    return results


def finding(
    result: AuditResult, status: AuditStatus, reason: str, **fields: object
) -> AuditResult:
    """Return *result* with what the audit found, and why."""
    return result.model_copy(update={"status": status, "reason": reason, **fields})


async def compare_image(
    result: AuditResult,
    copy: ServerCopy,
    art_type: ArtType,
    expected: str,
    read: Callable[[str], Awaitable[str]],
) -> tuple[AuditResult, str | None]:
    """Compare the image *copy* shows with the fingerprint *expected* there.

    *read* returns the fingerprint of the image at a link. The distance is the
    finding's ``hamming``, so its reason does not repeat it.

    Returns:
        What was found, and the link of the image shown.
    """
    url = await copy.provider.current_image_url(copy.server_item_id, art_type)
    if not url:
        reason = f"{result.server} has no {art_type.label} for it"
        return finding(result, AuditStatus.SERVER_MISSING, reason), None
    result.server_image_present = True
    shown = await read(url)
    if same_image(expected, shown):
        status, reason, distance = (
            AuditStatus.PHASH_MATCH,
            "The server shows this image",
            0,
        )
    else:
        status, reason, distance = (
            AuditStatus.PHASH_MISMATCH,
            "The server shows another image",
            hamming_distance(expected, shown),
        )
    return finding(result, status, reason, hamming=distance), url
