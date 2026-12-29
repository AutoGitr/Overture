"""Validating a chosen artwork link before any asset records it."""

lazy from dataclasses import dataclass

lazy from overture.catalog_contract.contract import canonical_art_url
lazy from overture.config import Settings
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import ArtType
lazy from overture.schemas.art import SaveArtRequest
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.content import Content
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.art_urls import PublicArtUrl, public_art_url
lazy from overture.utils.errors import InvalidRequestError, UnavailableError
lazy from overture.utils.image import is_valid_aspect_ratio
lazy from overture.utils.image_fetch import (
    RemoteImageError,
    is_valid_image_format,
)
lazy from overture.utils.security import remove_sensitive_url_params
lazy from overture.utils.ssrf import is_private_url


async def _validate_art_url(target_url: str, *, trusted_media_server: bool) -> None:
    """Reject a URL Overture will not download from.

    Raises:
        InvalidRequestError: When the format is unsupported, or the URL points
            somewhere only the server can reach.
    """
    if not is_valid_image_format(target_url):
        raise InvalidRequestError("Only JPG and PNG formats are allowed.")
    if not trusted_media_server and await is_private_url(target_url):
        raise InvalidRequestError(
            "Private/Local URLs are not allowed in the database.",
        )


@dataclass(frozen=True, slots=True)
class ArtSelection:
    """A validated artwork choice, ready to record for any slot.

    ``source`` is the link to download, or the uploaded image the cache
    keeps. ``stored_url`` is the link a slot records: ``None`` for an upload,
    and for a media-server image, which has no storable link: its download
    records the slot when it lands.
    """

    source: str | Content
    stored_url: PublicArtUrl | None = None


class ArtSelector:
    """Turn a requested artwork link into a validated :class:`ArtSelection`."""

    def __init__(
        self,
        *,
        app_config: Settings,
        database: Database,
        images: RemoteImages,
        image_cache: ImageCache,
    ) -> None:
        self._config = app_config
        self._database = database
        self._images = images
        self._image_cache = image_cache

    async def _resolve_art_dimensions(
        self,
        target_url: str,
        *,
        width: int | None,
        height: int | None,
    ) -> tuple[int, int]:
        """Return the image's dimensions, fetching them when the client omitted them.

        Raises:
            InvalidRequestError: When the link does not lead to an image
                Overture takes.
            UnavailableError: When its host does not answer, or rate-limits.
        """
        if width is not None and height is not None:
            return width, height

        try:
            return await self._images.size(target_url)
        except UnavailableError:
            raise
        except RemoteImageError as exc:
            raise InvalidRequestError(f"{exc}.") from exc

    async def _require_shape(
        self, art_type: ArtType, width: int | None, height: int | None
    ) -> None:
        """Check an image's shape against the configured tolerance.

        Raises:
            InvalidRequestError: When the aspect ratio is outside the tolerance.
        """
        async with self._database.read_session() as db:
            tolerance = (await get_app_settings(db)).aspect_ratio_tolerance
        if not is_valid_aspect_ratio(width or 0, height or 0, art_type, tolerance):
            raise InvalidRequestError(
                f"Invalid aspect ratio for {art_type.replace('_', ' ')}.",
            )

    async def fetch(self, art_type: ArtType, url: str, *, wait: bool) -> Content:
        """Fetch a chosen link and keep its image.

        Raises:
            InvalidRequestError: When its shape is outside the tolerance.
            RemoteImageError: When it cannot be fetched.
        """
        image = await self._images.fetch(url, wait=wait)
        content = await self._image_cache.keep(image.data)
        await self._require_shape(art_type, content.facts.width, content.facts.height)
        return content

    async def prepare(self, art_type: ArtType, body: SaveArtRequest) -> ArtSelection:
        """Validate the chosen artwork, measuring a link, before anything is recorded.

        A link is measured from its image when the request does not give its
        size, so a misshapen one is refused before its download is queued.

        Raises:
            InvalidRequestError: For art to generate, which only a
                collection has a title for; its service generates it and
                chooses the upload.
        """
        selection = await self.select(art_type, body)
        if not isinstance(selection.source, str):
            return selection
        width, height = await self._resolve_art_dimensions(
            selection.source, width=body.width, height=body.height
        )
        await self._require_shape(art_type, width, height)
        return selection

    async def select(self, art_type: ArtType, body: SaveArtRequest) -> ArtSelection:
        """Validate the chosen artwork without fetching a link.

        For a caller that downloads the link next and checks the bytes it gets.

        Raises:
            InvalidRequestError: For art to generate, which only a
                collection has a title for; its service generates it and
                chooses the upload.
        """
        if body.upload_hash is not None:
            upload = await self._image_cache.read(body.upload_hash)
            await self._require_shape(art_type, upload.facts.width, upload.facts.height)
            return ArtSelection(source=upload)
        # A request names a link, an upload or a style, so without the first two
        # it asks for generated art.
        if body.url is None:
            raise InvalidRequestError("Only collections have generated art")
        try:
            target_url = canonical_art_url(remove_sensitive_url_params(body.url))
        except ValueError as exc:
            raise InvalidRequestError(f"{exc}.") from exc
        await _validate_art_url(
            target_url,
            trusted_media_server=self._config.is_trusted_media_server_url(target_url),
        )
        return ArtSelection(
            source=target_url,
            stored_url=await public_art_url(target_url, app_config=self._config),
        )
