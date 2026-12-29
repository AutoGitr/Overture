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

lazy from overture.db.ledger import Destination, Evidence, content, delivery, read_asset
lazy from overture.db.models.asset import holds_content
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import ArtType, ServerAsset
lazy from overture.media_servers.registry import Provider
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.audio import audio_hash, downloaded_audio, ffprobe_duration
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.phash import same_image
lazy from overture.utils.present import present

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
        images: RemoteImages,
        image_cache: ImageCache,
        config_dir: Path,
    ) -> None:
        self._image_workers = image_workers
        self._images = images
        self._image_cache = image_cache
        self._config_dir = config_dir

    async def item_image(self, server_url: str) -> str:
        """Fingerprint the image a server shows for a title at *server_url*.

        Raises:
            OvertureError: When it cannot be fetched, or is not a usable image.
        """
        fetched = await self._images.fetch(server_url, wait=True, any_format=True)
        return await self._image_workers.compute_from_bytes(fetched.data)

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
        return await self.item_image(
            await provider.collection_image_url(
                server_item_id, art_type, None, current_url=server_url
            )
        )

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
            self._images.client(url),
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

    async def held_image(
        self, row: MediaCollection, art_type: ArtType
    ) -> tuple[str, str] | None:
        """The image Overture holds for a collection: its fingerprint and hash.

        One recorded without a fingerprint is given that of the copy Overture
        keeps.

        Raises:
            ConflictError: When Overture no longer keeps the image.
        """
        held = content(read_asset(row, art_type.server_asset))
        if held is None:
            return None
        fingerprint = held.fingerprint or present(
            (await self._image_cache.read(held.content_hash)).facts.fingerprint,
            "The fingerprint of a kept image",
        )
        return fingerprint, held.content_hash

    async def image_evidence(
        self,
        row: MediaCollection | None,
        art_type: ArtType,
        destination: Destination,
        provider: Provider,
        server_url: str | None,
    ) -> Evidence:
        """Whether a collection's copy shows the image Overture holds.

        *server_url* is the image the copy lists now, ``None`` when it shows none.
        """
        if row is None or server_url is None:
            return Evidence.DIFFERENT
        settled = self._unchanged(row, art_type.server_asset, destination, server_url)
        if settled is not None:
            return settled
        try:
            fingerprint, _ = present(
                await self.held_image(row, art_type), "The image of a content hash"
            )
            shown = await self.collection_image(
                provider, destination.server_copy[1], art_type, server_url
            )
        except EXPECTED_ERRORS as exc:
            logger.debug(
                "Could not check collection %s's %s: %s", row.id, art_type, exc
            )
            return Evidence.UNKNOWN
        return Evidence.SAME if same_image(fingerprint, shown) else Evidence.DIFFERENT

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
            themes = await provider.get_theme_songs(destination.server_copy[1])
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
