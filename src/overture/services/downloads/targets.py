"""The assets that downloads fill, and what the catalogs offer each."""

lazy from collections import defaultdict
lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from datetime import datetime

lazy from overture.db.ledger import read_asset
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    CollectionPosterStyle,
    RunSource,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.jobs.progress_log import asset_target
lazy from overture.services.catalog.index import CatalogIndex, CatalogPick
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.utils.present import present


def target_label(item: MediaItem, *, season: Season | None = None) -> str:
    """Name a title, or one of its seasons, as log lines and results do."""
    return f"{item.title} S{season.season_num:02d}" if season else item.title


@dataclass(frozen=True, slots=True)
class Target:
    """One asset of a title, a season or a collection."""

    owner: MediaItem | Season | MediaCollection
    kind: ServerAsset
    #: The title a season belongs to; the owner itself for a title.
    item: MediaItem | None = None

    @property
    def collection(self) -> MediaCollection | None:
        """The owner, when it is a collection."""
        return self.owner if isinstance(self.owner, MediaCollection) else None

    @property
    def title(self) -> MediaItem:
        """The title the asset belongs to, for a title's or a season's asset."""
        if isinstance(self.owner, MediaItem):
            return self.owner
        return present(self.item, "The title a season belongs to")

    @property
    def art_type(self) -> ArtType:
        """The art the asset is, for an artwork run's target."""
        return present(self.kind.art_type, "The theme's artwork slot")

    @property
    def asset(self) -> Asset:
        """The owner's asset of the target's kind."""
        return read_asset(self.owner, self.kind)

    @property
    def label(self) -> str:
        """The asset as every log line names it."""
        owner = self.owner
        if isinstance(owner, MediaCollection):
            return asset_target(owner.title, self.kind.value, collection=True)
        season = owner if isinstance(owner, Season) else None
        return asset_target(target_label(self.title, season=season), self.kind.value)

    @property
    def last_checked(self) -> datetime | None:
        """When an Assets run last finished with the asset's owner."""
        return self.owner.last_matched_at

    def download(
        self,
        source: str,
        *,
        uploaded: bool = False,
        poster_style: CollectionPosterStyle | None = None,
    ) -> JobTarget:
        """The download that makes the asset *source*: a link, a video or an upload."""
        collection = self.collection
        return JobTarget(
            self.kind,
            source,
            media_item_id=self.title.id if collection is None else None,
            season_id=self.owner.id if isinstance(self.owner, Season) else None,
            collection_id=collection.id if collection is not None else None,
            uploaded=uploaded,
            poster_style=poster_style,
        )

    def selected_download(self) -> JobTarget | None:
        """The download that fetches what the asset selects, if it selects anything."""
        asset = self.asset
        source = asset.url or asset.youtube_id or asset.upload_hash
        if source is None:
            return None
        return self.download(
            source,
            uploaded=asset.upload_hash is not None,
            poster_style=asset.poster_style,
        )


def title_targets(
    items: Sequence[MediaItem],
    seasons: Sequence[Season],
    wanted: Sequence[ServerAsset],
) -> list[Target]:
    """Every target of *items*: their own assets, then their seasons' posters."""
    by_item: defaultdict[int, list[Season]] = defaultdict(list)
    for season in seasons:
        by_item[season.media_item_id].append(season)
    targets: list[Target] = []
    for item in items:
        targets.extend(
            Target(item, kind)
            for kind in wanted
            if kind is not ServerAsset.SEASON_POSTER
        )
        if ServerAsset.SEASON_POSTER in wanted:
            targets.extend(
                Target(season, ServerAsset.SEASON_POSTER, item)
                for season in by_item[stored_id(item)]
            )
    return targets


def collection_targets(
    rows: Sequence[MediaCollection], wanted: Sequence[ServerAsset]
) -> list[Target]:
    """Every target of *rows*: a collection holds no season posters."""
    return [
        Target(row, kind)
        for row in rows
        for kind in wanted
        if kind is not ServerAsset.SEASON_POSTER
    ]


def catalog_pick(
    target: Target,
    sources: Sequence[RunSource],
    index: CatalogIndex,
) -> CatalogPick:
    """What the catalogs among *sources* offer *target*, or why none does."""
    if target.kind is ServerAsset.THEME:
        return index.theme(
            target.collection or target.title,
            [source for source in sources if isinstance(source, ThemeRunSource)],
        )
    if (row := target.collection) is not None:
        return index.collection_art(row, target.art_type)
    season = target.owner if isinstance(target.owner, Season) else None
    return index.art(target.title, target.art_type, season=season)
