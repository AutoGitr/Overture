"""What a media server's copy of a title or collection shows.

The one home of how a server copy's image and theme are read, and of what
counts as the same image or the same theme. Sync records a collection's
copies by it, collection art compares candidates with it, and Audit
reports and records what it finds by it, so a copy is never judged one way
by one operation and another way by another.

A server names its current image or theme by a link (Plex's carries the
collection's last edit time), so an unchanged link with the content already
delivered is taken as the same, and a changed one is settled by fingerprint.
Anything that cannot be read is :attr:`~overture.db.ledger.Evidence.UNKNOWN`,
which records nothing: that is no evidence the copy changed.
"""

lazy import logging
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from overture.db.ledger import (
    Destination,
    Evidence,
    delivery,
    holds_content,
    read_asset,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import ArtType, ServerAsset
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.registry import Provider
lazy from overture.services.art.uploads import ArtUploads
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils.audio import audio_hash, downloaded_audio, ffprobe_duration
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.image_fetch import fetch_image
lazy from overture.utils.phash import same_image

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ServedTheme:
    """The audio a server plays for a theme, as read from what it serves."""

    #: The hash of the audio alone, without tags a server may rewrite.
    audio_hash: str | None
    #: Seconds it plays, read only to describe how it differs from another.
    duration: float | None = None


class ServerCopies:
    """Read server copies, and compare what they show with Overture's content."""

    def __init__(
        self,
        *,
        image_workers: ImageWorkers,
        image_clients: ProxyClientManager,
        uploads: ArtUploads,
        config_dir: Path,
    ) -> None:
        self._image_workers = image_workers
        self._image_clients = image_clients
        self._uploads = uploads
        self._config_dir = config_dir

    async def _fingerprint(
        self,
        url: str,
        headers: dict[str, str],
        params: dict[str, str] | None = None,
    ) -> str:
        fetched = await fetch_image(
            url,
            await self._image_clients.get_client(url),
            allow_generic_image=True,
            allow_private=True,
            headers=headers,
            params=params,
        )
        return await self._image_workers.compute_from_bytes(fetched.data)

    async def item_image(self, provider: Provider, server_url: str) -> str:
        """Fingerprint the image a server shows for a title at *server_url*.

        Raises:
            OvertureError: When it cannot be fetched, or is not a usable image.
        """
        return await self._fingerprint(
            server_url, provider.get_download_headers(server_url)
        )

    async def collection_image(
        self,
        provider: Provider,
        server_item_id: str,
        art_type: ArtType,
        server_url: str,
    ) -> str:
        """Fingerprint the image a server copy of a collection shows at *server_url*.

        Raises:
            OvertureError: When it cannot be fetched, or is not a usable image.
        """
        request = await provider.build_collection_image_request(
            server_item_id, art_type, None, current_url=server_url
        )
        return await self._fingerprint(request.url, request.headers, request.params)

    async def served_theme(
        self, provider: Provider, url: str, *, compared_with: str | None = None
    ) -> ServedTheme:
        """Read the audio a server serves for a theme.

        Its length is read only when it is not the audio hashed as
        *compared_with*, where it describes the difference.

        Raises:
            UpstreamError: When the theme cannot be downloaded.
        """
        async with downloaded_audio(
            await self._image_clients.get_client(url),
            url,
            provider.get_download_headers(url),
            config_dir=self._config_dir,
        ) as path:
            served = await audio_hash(path)
            if compared_with is None or served is None or served == compared_with:
                return ServedTheme(served)
            return ServedTheme(served, await ffprobe_duration(path))

    @staticmethod
    def _unchanged(
        row: MediaCollection, kind: ServerAsset, destination: Destination, ref: str
    ) -> Evidence | None:
        """Settle a copy without fetching it, when its link alone decides.

        Returns ``None`` when only a fingerprint can.
        """
        asset = read_asset(row, kind)
        if asset.content_hash is None:
            return Evidence.DIFFERENT
        seen = delivery(asset, destination)
        if seen is not None and seen.observed_ref == ref and holds_content(seen, asset):
            return Evidence.SAME
        return None

    async def held_fingerprint(self, row: MediaCollection, kind: ServerAsset) -> str:
        """The fingerprint of the image Overture holds for a collection's *kind*.

        Raises:
            ConflictError: When Overture keeps no image for it, or one that
                cannot be decoded.
        """
        asset = read_asset(row, kind)
        if asset.content_hash is None:
            raise ConflictError("Overture holds no image for it")
        fingerprint = (
            asset.fingerprint
            or (await self._uploads.facts(asset.content_hash)).fingerprint
        )
        if fingerprint is None:
            raise ConflictError("The image Overture holds could not be decoded")
        return fingerprint

    async def image_evidence(
        self,
        row: MediaCollection | None,
        kind: ServerAsset,
        destination: Destination,
        provider: Provider,
        server_url: str | None,
    ) -> Evidence:
        """Whether a collection's copy shows the image Overture holds for *kind*.

        *server_url* is the image the copy lists now, ``None`` when it shows none.
        """
        if row is None or server_url is None:
            return Evidence.DIFFERENT
        if (settled := self._unchanged(row, kind, destination, server_url)) is not None:
            return settled
        art_type = kind.art_type
        if art_type is None:
            raise ValueError("Only artwork is an image")
        try:
            held = await self.held_fingerprint(row, kind)
            shown = await self.collection_image(
                provider, destination.server_item_id or "", art_type, server_url
            )
        except EXPECTED_ERRORS as exc:
            logger.debug("Could not check collection %s's %s: %s", row.id, kind, exc)
            return Evidence.UNKNOWN
        return Evidence.SAME if same_image(held, shown) else Evidence.DIFFERENT

    async def theme_evidence(
        self,
        row: MediaCollection | None,
        destination: Destination,
        provider: Provider,
        theme_ref: str | None,
    ) -> Evidence:
        """Whether an uploaded copy plays the theme Overture holds.

        *theme_ref* is the theme the copy lists now, ``None`` when it has none.
        The audio is compared without its tags, which a server may rewrite.
        Its hash depends on the ffmpeg build, so after an upgrade a copy can
        read as different once, and the next upload records it anew.
        """
        if row is None or theme_ref is None:
            return Evidence.DIFFERENT
        settled = self._unchanged(row, ServerAsset.THEME, destination, theme_ref)
        if settled is not None:
            return settled
        expected = read_asset(row, ServerAsset.THEME).fingerprint
        if expected is None:
            return Evidence.UNKNOWN
        try:
            themes = await provider.get_theme_songs(destination.server_item_id or "")
            url = themes[0].url if themes else None
            if url is None:
                return Evidence.UNKNOWN
            served = (await self.served_theme(provider, url)).audio_hash
        except EXPECTED_ERRORS as exc:
            logger.debug("Could not check collection %s's theme: %s", row.id, exc)
            return Evidence.UNKNOWN
        if served is None:
            return Evidence.UNKNOWN
        return Evidence.SAME if served == expected else Evidence.DIFFERENT
