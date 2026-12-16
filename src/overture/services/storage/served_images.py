"""The cached images of local artwork, and their thumbnails, as served."""

lazy from collections.abc import Awaitable, Callable

lazy from overture.domain import ImageSize
lazy from overture.services.served import Keep, ServedFile
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.image import THUMB_MEDIA_TYPE, UnsupportedImageFormatError


async def cached_image(
    cache: ImageCache,
    file_hash: str,
    *,
    restore: Callable[[], Awaitable[CachedOriginal]],
    size: ImageSize | None,
    current: bool,
) -> ServedFile:
    """Return the cached image for *file_hash*, or its thumbnail when *size* is set.

    A kept thumbnail is served directly without looking up the original; *restore*
    is called only when the original is needed and missing from the cache.
    The browser may keep the response for good only when *current*: the URL
    named the very image served, so a slot whose image changed since is never
    shown stale.

    Raises:
        InvalidRequestError: When the thumbnail cannot be rendered from the image.
    """
    # A URL that names the hash of the image it serves: those bytes never change.
    keep = Keep.FOREVER if current else Keep.NEVER
    if size is not None and (existing := await cache.existing_thumb(file_hash)):
        path, stat_result = existing
        return ServedFile(path, THUMB_MEDIA_TYPE, keep, stat=stat_result)
    original = await cache.original(file_hash)
    if original is None:
        original = await restore()
    if size is None:
        return ServedFile(original.path, original.media_type, keep, stat=original.stat)
    try:
        thumb = await cache.thumb(original)
    except UnsupportedImageFormatError as exc:
        raise InvalidRequestError("Unreadable image file") from exc
    return ServedFile(thumb, THUMB_MEDIA_TYPE, keep)
