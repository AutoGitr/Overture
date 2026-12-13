"""Provider artwork URL reconciliation helpers.

Copies safe, publicly reachable poster/background URLs from a media-server
provider snapshot onto local ``MediaItem``/``Season`` records, without ever
overwriting a value the app has already resolved unless explicitly allowed.
"""

lazy from collections.abc import Iterable, Mapping

lazy from overture.config import Settings
lazy from overture.db.ledger import Selection, read_asset, select_art, selection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import ArtType
lazy from overture.media_servers.adapters import ServerItem
lazy from overture.utils.art_urls import PublicArtUrl, public_art_url

#: Provider artwork URLs mapped to the public form they resolved to.
type ResolvedArtUrls = Mapping[str, PublicArtUrl]


async def resolve_provider_art_urls(
    server_item: ServerItem, *, app_config: Settings
) -> ResolvedArtUrls:
    """Resolve one provider item's artwork URLs to their public form.

    A resolution can be a name lookup, so it happens before the item's
    transaction opens rather than inside it.
    """
    return {
        url: public
        for url in set(_art_urls(server_item))
        if (public := await public_art_url(url, app_config=app_config))
    }


def _art_urls(server_item: ServerItem) -> Iterable[str]:
    """Yield every artwork URL one provider item carries."""
    for url in (
        server_item.poster_url,
        server_item.background_url,
        *(season.poster_url for season in server_item.seasons),
    ):
        if url:
            yield url


def apply_provider_art_urls(
    item: MediaItem,
    server_item: ServerItem,
    resolved: ResolvedArtUrls,
    *,
    only_missing: bool,
) -> bool:
    """Copy safe provider art URLs into the selected item asset slots."""
    # Both slots are applied before the result is combined: `or` between the
    # calls would skip the background as soon as the poster had changed.
    poster = apply_provider_art_url(
        item,
        ArtType.POSTER,
        server_item.poster_url,
        resolved,
        only_missing=only_missing,
    )
    background = apply_provider_art_url(
        item,
        ArtType.BACKGROUND,
        server_item.background_url,
        resolved,
        only_missing=only_missing,
    )
    return poster or background


def apply_provider_art_url(
    owner: MediaItem | Season,
    art_type: ArtType,
    url_val: str | None,
    resolved: ResolvedArtUrls,
    *,
    only_missing: bool,
) -> bool:
    """Persist a safe provider artwork URL while preserving local state."""
    kind = art_type.server_asset
    saved = selection(read_asset(owner, kind))

    if only_missing and saved is not None:
        return False
    clean_url = resolved.get(url_val) if url_val else None
    if not clean_url or saved == Selection(url=clean_url):
        return False

    select_art(owner, kind, clean_url)
    return True
