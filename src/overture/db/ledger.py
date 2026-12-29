"""The only writer of assets: what Overture chose, holds and placed where.

Every change to an :class:`~overture.db.models.asset.Asset` or its deliveries
is one of the named transitions here, which items, seasons, collections and
themes share.

The functions work on rows loaded in a session the caller owns, and write
nothing until it flushes.
"""

lazy from collections.abc import Iterable, Sequence
lazy from dataclasses import dataclass
lazy from enum import StrEnum
lazy from functools import cache
lazy from typing import Protocol

lazy from overture.db.models.asset import (
    Asset,
    AssetDelivery,
    AssetFacts,
    DeliveryFacts,
    holds_content,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import (
    ArtGeneration,
    ArtSource,
    AssetStatus,
    CollectionPosterStyle,
    DeliveryChannel,
    MediaType,
    ServerAsset,
    ThemeIdSource,
    ThemeRunSource,
)
lazy from overture.utils.art_urls import PublicArtUrl, selected_art_source

type Owner = MediaItem | Season | MediaCollection


class HoldsAssets[A: AssetFacts = AssetFacts](Protocol):
    """An owner's assets to read: an :data:`Owner`, or rows of their columns."""

    @property
    def assets(self) -> Sequence[A]:
        """The owner's poster, background and theme."""
        ...


@dataclass(frozen=True, slots=True)
class ContentFacts:
    """The bytes a selection is: their hash and what they show or play."""

    content_hash: str
    fingerprint: str | None = None
    width: int | None = None
    height: int | None = None
    #: Seconds of a theme's audio.
    duration: int | None = None


@dataclass(frozen=True, slots=True)
class FileFacts:
    """What one inspection of a file at a destination established.

    The stat revision is ``None`` when the file's metadata could not be read,
    so the next inspection reads it again even if it did not change.
    """

    file_hash: str
    file_mtime_ns: int | None
    file_size: int | None
    fingerprint: str | None = None
    width: int | None = None
    height: int | None = None
    duration: int | None = None

    def content(self) -> ContentFacts:
        """Return the file's bytes as the content of a selection."""
        return ContentFacts(
            self.file_hash, self.fingerprint, self.width, self.height, self.duration
        )


@dataclass(frozen=True, slots=True)
class Destination:
    """One place an asset's content has to be.

    Without a server it is the item's local folder; with one, that server's
    copy of a collection.
    """

    server_id: int | None = None
    server_item_id: str | None = None
    channel: DeliveryChannel = DeliveryChannel.FILE

    @property
    def key(self) -> tuple[int | None, str | None]:
        """The destination's server and server item, which identify it."""
        return self.server_id, self.server_item_id

    @property
    def server_copy(self) -> tuple[int, str]:
        """The server and its collection this destination is.

        Raises:
            ValueError: When it is the local folder, which is no server copy.
        """
        if self.server_id is None or self.server_item_id is None:
            raise ValueError("The local folder is no server copy")
        return self.server_id, self.server_item_id


#: The item's or season's local folder, which every file asset is written to.
LOCAL = Destination()


class Evidence(StrEnum):
    """What a check of one destination found against the asset's content."""

    #: The destination holds the content.
    SAME = "same"
    #: It holds something else, or nothing.
    DIFFERENT = "different"
    #: It could not be read: no evidence either way, so nothing changes.
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Selection:
    """What an asset selects: an artwork link, a kept image, or a video."""

    url: PublicArtUrl | None = None
    upload_hash: str | None = None
    youtube_id: str | None = None


# --- Reading -----------------------------------------------------------------


def find_asset[A: AssetFacts](owner: HoldsAssets[A], kind: ServerAsset) -> A | None:
    """Return the owner's asset of *kind*, or ``None`` when it has none."""
    for asset in owner.assets:
        if asset.kind == kind:
            return asset
    return None


@cache
def _blank(kind: ServerAsset) -> Asset:
    """An asset recording nothing, which must never be written to."""
    return Asset(kind=kind)


def read_asset[A: AssetFacts](owner: HoldsAssets[A], kind: ServerAsset) -> A | Asset:
    """Return the owner's asset of *kind*, or a shared blank one to read from."""
    return find_asset(owner, kind) or _blank(kind)


def selection(asset: Asset) -> Selection | None:
    """Return what the asset selects, or ``None`` when it selects nothing."""
    if asset.url is None and asset.upload_hash is None and asset.youtube_id is None:
        return None
    return Selection(asset.url, asset.upload_hash, asset.youtube_id)


def art_source(asset: AssetFacts) -> ArtSource | None:
    """Return where an artwork asset's selection comes from, if it has one."""
    if asset.generated_style:
        return ArtSource.GENERATED
    return ArtSource.UPLOAD if asset.upload_hash else selected_art_source(asset.url)


def generation(asset: Asset) -> ArtGeneration | None:
    """Return how Overture drew the asset's art, if it drew it."""
    if asset.generated_style is None:
        return None
    return ArtGeneration(asset.generated_style, title_only=asset.generated_title_only)


def content(asset: Asset) -> ContentFacts | None:
    """Return the content Overture holds for the selection, or ``None``."""
    if asset.content_hash is None:
        return None
    return ContentFacts(
        asset.content_hash, asset.fingerprint, asset.width, asset.height, asset.duration
    )


def delivery(asset: Asset, destination: Destination = LOCAL) -> AssetDelivery | None:
    """Return the asset's delivery to *destination*, or ``None``."""
    for row in asset.deliveries:
        if _key(row) == destination.key:
            return row
    return None


def _key(row: AssetDelivery) -> tuple[int | None, str | None]:
    return row.server_id, row.server_item_id


def file_facts(row: DeliveryFacts | None) -> FileFacts | None:
    """Return what the last inspection of a delivered file found, or ``None``."""
    if row is None or row.observed_hash is None or row.channel != DeliveryChannel.FILE:
        return None
    return FileFacts(
        row.observed_hash,
        row.file_mtime_ns,
        row.file_size,
        row.fingerprint,
        row.width,
        row.height,
        row.duration,
    )


def local_file(asset: AssetFacts) -> FileFacts | None:
    """Return the facts of the file in the item's own folder, or ``None``."""
    return file_facts(
        next((row for row in asset.deliveries if row.server_id is None), None)
    )


def dimensions(asset: AssetFacts) -> tuple[int | None, int | None]:
    """Return the size of the image in place: the local file's, else the content's.

    A collection keeps no local file, so what it shows is the content uploaded.
    """
    file = local_file(asset)
    return (file.width, file.height) if file else (asset.width, asset.height)


def missing_deliveries(asset: Asset) -> list[AssetDelivery]:
    """Return the deliveries that do not hold the asset's content."""
    return [row for row in asset.deliveries if not holds_content(row, asset)]


# --- Writing -----------------------------------------------------------------


def _owned(owner: Owner, kind: ServerAsset) -> Asset:
    """Return the owner's asset of *kind*, attaching a new row when it has none."""
    existing = find_asset(owner, kind)
    if existing is not None:
        return existing
    if isinstance(owner, MediaCollection):
        created = Asset(collection_id=owner.id, kind=kind)
    elif isinstance(owner, Season):
        created = Asset(season_id=owner.id, kind=kind)
    else:
        created = Asset(media_item_id=owner.id, kind=kind)
    owner.assets.append(created)
    return created


def place(
    owner: Owner,
    kind: ServerAsset,
    destinations: Iterable[Destination],
) -> Asset:
    """Make *destinations* the places the owner's *kind* has to be.

    A destination already placed keeps what was seen there; one no longer
    listed is dropped with it.
    """
    wanted = {destination.key: destination for destination in destinations}
    if not wanted and find_asset(owner, kind) is None:
        return read_asset(owner, kind)
    asset = _owned(owner, kind)
    for row in list(asset.deliveries):
        if _key(row) not in wanted:
            asset.deliveries.remove(row)
    for destination in wanted.values():
        row = delivery(asset, destination)
        if row is None:
            _add(asset, destination)
        else:
            if row.channel != destination.channel:
                _forget(row)
            row.channel = destination.channel
    return asset


def _forget(row: AssetDelivery) -> None:
    """Forget everything seen at a delivery, which now names another place."""
    row.observed_hash = None
    row.observed_ref = None
    row.file_mtime_ns = None
    row.file_size = None
    row.fingerprint = None
    row.width = None
    row.height = None
    row.duration = None


def place_local(
    owner: MediaItem | Season,
    kinds: Iterable[ServerAsset],
    *,
    folder: bool,
    moved: bool = False,
) -> None:
    """Place an item's or season's assets in its local folder, if it has one.

    A *moved* folder holds none of the files seen in the old one, so what
    was seen there is forgotten.
    """
    for kind in kinds:
        asset = place(owner, kind, (LOCAL,) if folder else ())
        if moved and (row := delivery(asset)) is not None:
            # Cleared in place: a replacement row would be inserted before
            # the old one is deleted, against the one-local-row index.
            _forget(row)


def set_needed(owner: Owner, kind: ServerAsset, *, needed: bool) -> Asset:
    """Record whether anything is wanted for the owner's *kind*.

    An asset nothing is wanted for (``needed`` false) is complete as it is.
    """
    if needed and find_asset(owner, kind) is None:
        return read_asset(owner, kind)
    asset = _owned(owner, kind)
    asset.needed = needed
    return asset


def select_art(
    owner: Owner,
    kind: ServerAsset,
    url: PublicArtUrl,
    *,
    poster_style: CollectionPosterStyle | None = None,
) -> Asset:
    """Select the artwork at *url*; content held for another selection goes.

    A collection's poster takes *poster_style*, the OvertureDB poster it is
    contributed as.
    """
    asset = _owned(owner, kind)
    if (asset.url, asset.upload_hash) != (url, None):
        _forget_content(asset)
    asset.url = url
    asset.upload_hash = None
    asset.poster_style = poster_style
    asset.generated_style = None
    asset.generated_title_only = False
    return asset


def select_upload(
    owner: Owner,
    kind: ServerAsset,
    upload_hash: str,
    *,
    generated: ArtGeneration | None = None,
) -> Asset:
    """Select the image Overture keeps as *upload_hash*.

    *generated* says how Overture drew it, for an image it made.
    """
    asset = _owned(owner, kind)
    if (asset.url, asset.upload_hash) != (None, upload_hash):
        _forget_content(asset)
    asset.url = None
    asset.upload_hash = upload_hash
    asset.poster_style = None
    asset.generated_style = generated.style if generated else None
    asset.generated_title_only = generated.title_only if generated else False
    return asset


def select_theme(
    owner: Owner,
    youtube_id: str,
    *,
    source: ThemeIdSource,
    title: str | None,
    duration: int | None,
    found_by: ThemeRunSource | None = None,
) -> Asset:
    """Select the YouTube video *youtube_id* as the theme, and how it was found.

    *found_by* names the catalog or search a collection's video came from.
    """
    asset = _owned(owner, ServerAsset.THEME)
    if asset.youtube_id != youtube_id:
        _forget_content(asset)
    asset.youtube_id = youtube_id
    asset.youtube_id_source = source
    asset.theme_found_by = found_by
    asset.youtube_title = title
    asset.youtube_duration = duration
    asset.provenance_cleared = False
    return asset


def clear_selection(owner: Owner, kind: ServerAsset) -> None:
    """Forget the selection and its content; what deliveries hold is kept.

    A theme's provenance stays cleared until a video is selected again, so a
    later inspection does not read the old video back from the file.
    """
    asset = find_asset(owner, kind)
    if asset is None and kind is not ServerAsset.THEME:
        return
    asset = asset or _owned(owner, kind)
    asset.url = None
    asset.upload_hash = None
    asset.youtube_id = None
    asset.youtube_id_source = None
    asset.theme_found_by = None
    asset.youtube_title = None
    asset.youtube_duration = None
    asset.poster_style = None
    asset.generated_style = None
    asset.generated_title_only = False
    asset.provenance_cleared = kind is ServerAsset.THEME
    _forget_content(asset)


def _forget_content(asset: Asset) -> None:
    asset.content_hash = None
    asset.fingerprint = None
    asset.width = None
    asset.height = None
    asset.duration = None


def record_content(owner: Owner, kind: ServerAsset, facts: ContentFacts) -> Asset:
    """Record *facts* as the bytes the current selection is."""
    asset = _owned(owner, kind)
    asset.content_hash = facts.content_hash
    asset.fingerprint = facts.fingerprint
    asset.width = facts.width
    asset.height = facts.height
    asset.duration = facts.duration
    return asset


def record_file(
    owner: Owner,
    kind: ServerAsset,
    facts: FileFacts | None,
    *,
    destination: Destination = LOCAL,
) -> Asset | None:
    """Record what an inspection found at a file destination: *facts*, or none.

    A found file places its destination if it was not, as it proves the asset
    is kept there; an absent one places nothing.

    Returns:
        The asset, or ``None`` when an absent file found nothing to record.
    """
    asset = find_asset(owner, kind)
    row = delivery(asset, destination) if asset is not None else None
    if facts is None:
        if asset is None or row is None:
            return asset
        _forget(row)
    else:
        asset = asset or _owned(owner, kind)
        row = row or _add(asset, destination)
        row.observed_hash = facts.file_hash
        row.file_mtime_ns = facts.file_mtime_ns
        row.file_size = facts.file_size
        row.fingerprint = facts.fingerprint
        row.width = facts.width
        row.height = facts.height
        row.duration = facts.duration
    return asset


def record_written(
    owner: Owner,
    kind: ServerAsset,
    facts: FileFacts,
) -> Asset:
    """Record a file Overture wrote for the selection: its content, delivered."""
    record_content(owner, kind, facts.content())
    record_file(owner, kind, facts)
    return read_asset(owner, kind)


def confirm_delivery(
    owner: Owner,
    kind: ServerAsset,
    destination: Destination,
    *,
    ref: str | None,
) -> Asset:
    """Record that *destination* received the asset's content, named *ref* there.

    Raises:
        ValueError: When the asset has no content to have delivered.
    """
    asset = _owned(owner, kind)
    if asset.content_hash is None:
        raise ValueError("Only content Overture holds can be delivered")
    row = delivery(asset, destination) or _add(asset, destination)
    row.observed_hash = asset.content_hash
    row.observed_ref = ref
    return asset


def observe(
    owner: Owner,
    kind: ServerAsset,
    destination: Destination,
    evidence: Evidence,
    *,
    ref: str | None,
) -> Asset | None:
    """Record what a check of a server copy found: *evidence*, and *ref*.

    *ref* is what the server names its current image or theme by, ``None``
    when it shows none. Only :attr:`Evidence.DIFFERENT` takes the content
    away from the copy, and only :attr:`Evidence.SAME` gives it the content.
    :attr:`Evidence.UNKNOWN` leaves the copy as it was, *ref* included: a copy
    that could not be read proves nothing about what it shows, and keeping
    the ref it was confirmed under makes the next check read it again.
    """
    asset = find_asset(owner, kind)
    row = delivery(asset, destination) if asset is not None else None
    if asset is None or row is None or evidence is Evidence.UNKNOWN:
        return asset
    if evidence is Evidence.SAME and asset.content_hash is not None:
        row.observed_hash = asset.content_hash
    else:
        row.observed_hash = None
    row.observed_ref = ref
    return asset


def _add(asset: Asset, destination: Destination) -> AssetDelivery:
    """Attach a delivery of *asset* to *destination*; a flush gives it its key."""
    row = AssetDelivery(
        server_id=destination.server_id,
        server_item_id=destination.server_item_id,
        channel=destination.channel,
    )
    asset.deliveries.append(row)
    return row


def combined_status(parts: Iterable[AssetStatus]) -> AssetStatus:
    """Return the status of assets taken together: complete only if all are.

    No parts at all are missing, so a show without a tracked season never has
    complete season posters.
    """
    parts = list(parts)
    if parts and all(part is AssetStatus.COMPLETE for part in parts):
        return AssetStatus.COMPLETE
    if any(part is not AssetStatus.MISSING for part in parts):
        return AssetStatus.PARTIAL
    return AssetStatus.MISSING


@dataclass(frozen=True, slots=True)
class ItemArtStatus:
    """An item's artwork taken together, and a show's season posters on their own."""

    art: AssetStatus
    #: ``None`` for a movie, which has no seasons.
    season_posters: AssetStatus | None


def item_art_status(
    media_type: MediaType, item: HoldsAssets, seasons: Iterable[HoldsAssets]
) -> ItemArtStatus:
    """Return the status of an item's artwork; *seasons* are its tracked seasons.

    A show's artwork is complete only with a complete poster for every
    tracked season, so a show without one never is.
    """
    parts = [
        read_asset(item, ServerAsset.POSTER).status,
        read_asset(item, ServerAsset.BACKGROUND).status,
    ]
    if media_type is not MediaType.SHOW:
        return ItemArtStatus(combined_status(parts), None)
    season_posters = combined_status(
        read_asset(season, ServerAsset.SEASON_POSTER).status for season in seasons
    )
    return ItemArtStatus(combined_status([*parts, season_posters]), season_posters)
