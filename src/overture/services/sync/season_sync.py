"""Season upsert reconciliation for TV show media items."""

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import place_local
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, ServerAsset
lazy from overture.media_servers.adapters import ServerSeason, image_version
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.sync.art_urls import ResolvedArtUrls, apply_provider_art_url


async def upsert_seasons(
    session: AsyncSession,
    item: MediaItem,
    season_data: list[ServerSeason],
    resolved: ResolvedArtUrls,
    *,
    server_id: int,
    lead: bool,
    only_missing_art: bool,
    moved: bool = False,
) -> None:
    """Record one server's seasons of a show.

    The lead server describes the seasons: their titles, file counts and
    artwork. Any server adds a season the title lacks, and records its own
    ID of each. Each season's poster goes in the show's folder; *moved*
    says the show's folder changed.
    """
    item_id = stored_id(item)
    seasons = await SeasonRepository(session).map_by_number_for_item(item_id)
    found_by_num = {found.num: found for found in season_data}
    for num, found in found_by_num.items():
        title = found.title or (f"Season {num}" if num > 0 else "Specials")
        season = seasons.get(num)
        if season is None:
            seasons[num] = Season(
                media_item_id=item_id,
                season_num=num,
                title=title,
                episode_count=found.episode_count,
            )
            session.add(seasons[num])
        elif lead:
            season.title = title
            season.episode_count = found.episode_count
    if lead:
        for num in seasons.keys() - found_by_num.keys():
            seasons[num].episode_count = 0

    await session.flush()
    for season in seasons.values():
        place_local(
            season,
            (ServerAsset.SEASON_POSTER,),
            folder=item.folder_path is not None,
            moved=moved,
        )

    copies = CopyRepository(session)
    for num, season in seasons.items():
        listed = found_by_num.get(num)
        await copies.set_season_copy(
            stored_id(season),
            server_id,
            listed.server_item_id if listed else None,
            image_version(listed.poster_url) if listed else None,
        )

    if not lead:
        return
    for num, found in found_by_num.items():
        apply_provider_art_url(
            seasons[num],
            ArtType.SEASON_POSTER,
            found.poster_url,
            resolved,
            only_missing=only_missing_art,
        )
