"""Season reconciliation for TV show media items."""

lazy from overture.db.ledger import place_local
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.domain import ArtType, ServerAsset
lazy from overture.media_servers.adapters import ServerSeason, image_version
lazy from overture.services.sync.art_urls import ResolvedArtUrls, apply_provider_art_url


def record_seasons(
    item: MediaItem,
    season_data: list[ServerSeason],
    resolved: ResolvedArtUrls,
    *,
    server_id: int,
    lead: bool,
    only_missing_art: bool,
    moved: bool = False,
) -> None:
    """Record one server's seasons of a show loaded with its own.

    The lead server describes the seasons: their titles, file counts and
    artwork. Any server adds a season the title lacks, and records its own
    ID of each. Each season's poster goes in the show's folder; *moved*
    says the show's folder changed.
    """
    seasons = {season.season_num: season for season in item.seasons}
    found_by_num = {found.num: found for found in season_data}
    for num, found in found_by_num.items():
        title = found.title or (f"Season {num}" if num > 0 else "Specials")
        season = seasons.get(num)
        if season is None:
            seasons[num] = Season(
                season_num=num,
                title=title,
                episode_count=found.episode_count,
                copies=[],
            )
            item.seasons.append(seasons[num])
        elif lead:
            season.title = title
            season.episode_count = found.episode_count
    for num, season in seasons.items():
        found = found_by_num.get(num)
        if lead and found is None:
            season.episode_count = 0
        place_local(
            season,
            (ServerAsset.SEASON_POSTER,),
            folder=item.folder_path is not None,
            moved=moved,
        )
        _record_copy(season, server_id, found)
        if lead and found is not None:
            apply_provider_art_url(
                season,
                ArtType.SEASON_POSTER,
                found.poster_url,
                resolved,
                only_missing=only_missing_art,
            )


def _record_copy(season: Season, server_id: int, found: ServerSeason | None) -> None:
    """Record a server's ID of a season and the version of the poster it shows.

    A season it does not list, or lists without an ID, is one it does not hold.
    """
    copy = next((each for each in season.copies if each.server_id == server_id), None)
    if found is None or not found.server_item_id:
        if copy is not None:
            season.copies.remove(copy)
        return
    if copy is None:
        copy = SeasonCopy(server_id=server_id, server_item_id=found.server_item_id)
        season.copies.append(copy)
    copy.server_item_id = found.server_item_id
    copy.poster_version = image_version(found.poster_url)
