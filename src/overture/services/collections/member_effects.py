"""What a sync does beyond membership: requests, Radarr and Sonarr tags, Home order."""

lazy from collections import Counter
lazy from collections.abc import Sequence

lazy from overture.db.models.settings import AppSettings
lazy from overture.domain import ARR_ADDED_TAG, MediaType
lazy from overture.integrations.arr import ArrClient, ArrRequest, ArrTitle
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.repositories.collection_items import CollectionItem
lazy from overture.schemas.collections import (
    CollectionMissing,
    CollectionMissingTitle,
    CollectionRequestResult,
)
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.utils.errors import InvalidRequestError, OvertureError

#: Missing titles the panel lists, each looked up on TMDB once.
MISSING_LIMIT = 100


class MemberEffects:
    """Compare a collection's lists with the library, and act on Radarr or Sonarr."""

    def __init__(self, *, sources: SourceResolver, tmdb: TMDBClient) -> None:
        self._sources = sources
        self._tmdb = tmdb

    async def missing_ids(
        self,
        criteria: FilterGroup,
        media_type: MediaType,
        items: Sequence[CollectionItem],
        *,
        region: str,
    ) -> list[int]:
        """TMDB IDs the criteria's lists hold and the library lacks, in list order."""
        have = {item.tmdb_id for item in items if item.tmdb_id is not None}
        found: dict[int, None] = {}
        for source in criteria.listing_sources():
            for tmdb_id in await self._sources.tmdb_ids(
                source, media_type, region=region
            ):
                if tmdb_id not in have:
                    found.setdefault(tmdb_id, None)
        return list(found)

    async def missing(
        self,
        criteria: FilterGroup,
        media_type: MediaType,
        items: Sequence[CollectionItem],
        *,
        region: str,
    ) -> CollectionMissing:
        """The first missing titles, and whether Radarr or Sonarr has each."""
        ids = await self.missing_ids(criteria, media_type, items, region=region)
        arr = self._sources.arr(media_type)
        held = (
            _external_ids(await arr.titles(), media_type)
            if arr.configured
            else set[int]()
        )
        titles: list[CollectionMissingTitle] = []
        for tmdb_id in ids[:MISSING_LIMIT]:
            details = await self._tmdb.get_details(media_type, tmdb_id)
            if details is None:
                continue
            external = tmdb_id if media_type is MediaType.MOVIE else details.tvdb_id
            titles.append(
                CollectionMissingTitle(
                    tmdb_id=tmdb_id,
                    title=details.title,
                    year=details.year,
                    poster_url=details.poster_url,
                    media_type=media_type,
                    requested=external in held,
                    requestable=arr.configured,
                )
            )
        return CollectionMissing(
            titles=titles,
            truncated=len(ids) > MISSING_LIMIT,
            requestable=arr.configured,
        )

    async def request(
        self,
        media_type: MediaType,
        tmdb_ids: Sequence[int],
        library: Sequence[CollectionItem],
        settings: AppSettings,
    ) -> CollectionRequestResult:
        """Add titles of one library to Radarr or Sonarr.

        Each goes to the root folder holding most of the library's titles there,
        with the configured profile, and carries :data:`ARR_ADDED_TAG`, so
        Radarr and Sonarr show which titles Overture requested.
        """
        arr = self._sources.arr(media_type)
        titles = await arr.titles()
        held = _external_ids(titles, media_type)
        request: ArrRequest | None = None
        result = CollectionRequestResult()
        for tmdb_id in tmdb_ids:
            try:
                external = await self._external_id(media_type, tmdb_id)
            except OvertureError as exc:
                result.errors.append(f"TMDB {tmdb_id}: {exc}")
                continue
            if external is None:
                result.errors.append(f"TMDB {tmdb_id} has no TVDB ID for Sonarr")
                continue
            if external in held:
                result.present += 1
                continue
            # Settled once, at the first title to add: what it lacks, every title lacks.
            request = request or await _arr_request(
                arr, media_type, titles, library, settings
            )
            try:
                await arr.add(external, request)
            except OvertureError as exc:
                result.errors.append(f"TMDB {tmdb_id}: {exc}")
                continue
            held.add(external)
            result.requested += 1
        return result

    async def tag(
        self, media_type: MediaType, tag: str, members: Sequence[CollectionItem]
    ) -> None:
        """Give the tag to exactly the members among Radarr's or Sonarr's titles."""
        arr = self._sources.arr(media_type)
        tag_id = await arr.tag_id(tag)
        wanted = {
            external
            for item in members
            if (
                external := item.tmdb_id
                if media_type is MediaType.MOVIE
                else item.tvdb_id
            )
            is not None
        }
        titles = await arr.titles()
        add = [
            title.id
            for title in titles
            if _external_id(title, media_type) in wanted and tag_id not in title.tags
        ]
        remove = [
            title.id
            for title in titles
            if tag_id in title.tags and _external_id(title, media_type) not in wanted
        ]
        await arr.edit_tag(tag_id, add, add=True)
        await arr.edit_tag(tag_id, remove, add=False)

    async def _external_id(self, media_type: MediaType, tmdb_id: int) -> int | None:
        """Radarr adds by TMDB ID; Sonarr by TVDB ID, which TMDB knows."""
        if media_type is MediaType.MOVIE:
            return tmdb_id
        details = await self._tmdb.get_details(media_type, tmdb_id)
        return details.tvdb_id if details else None


async def _arr_request(
    arr: ArrClient,
    media_type: MediaType,
    titles: Sequence[ArrTitle],
    library: Sequence[CollectionItem],
    settings: AppSettings,
) -> ArrRequest:
    movie = media_type is MediaType.MOVIE
    name = "Radarr" if movie else "Sonarr"
    profile = (
        settings.radarr_quality_profile_id
        if movie
        else settings.sonarr_quality_profile_id
    )
    if profile is None:
        raise InvalidRequestError(f"Choose a {name} quality profile in Settings")
    folder = library_root_folder(
        await arr.root_folders(), titles, _library_ids(library, media_type), media_type
    )
    if folder is None:
        kind = "movies" if movie else "shows"
        raise InvalidRequestError(
            f"{name} holds none of this library's {kind} yet, so Overture can't "
            f"tell which root folder to add them to; add one there first",
        )
    return ArrRequest(
        root_folder=folder,
        quality_profile_id=profile,
        search=settings.radarr_search if movie else settings.sonarr_search,
        tag_ids=(await arr.tag_id(ARR_ADDED_TAG),),
    )


def library_root_folder(
    folders: Sequence[str],
    titles: Sequence[ArrTitle],
    library: set[int],
    media_type: MediaType,
) -> str | None:
    """The root folder holding most of a library's titles in Radarr or Sonarr.

    A library's titles share its folders, which Radarr or Sonarr see by their
    own paths; matching titles by ID needs no mapping between the two.

    Args:
        folders: The server's root folders.
        titles: Every title the server holds.
        library: The library's TMDB IDs for Radarr, or TVDB IDs for Sonarr.
        media_type: Which of the two.

    Returns:
        The folder, or ``None`` when the server holds none of the library's titles.
    """
    held = Counter(
        folder
        for title in titles
        if title.path is not None
        and _external_id(title, media_type) in library
        and (folder := _root_folder(title.path, folders)) is not None
    )
    return held.most_common(1)[0][0] if held else None


def _root_folder(path: str, folders: Sequence[str]) -> str | None:
    """The deepest root folder *path* lies in, on Linux or Windows paths alike."""
    within = [
        folder
        for folder in folders
        if (root := folder.rstrip("/\\"))
        and path.casefold().startswith(root.casefold())
        and path[len(root) : len(root) + 1] in {"/", "\\"}
    ]
    return max(within, key=len, default=None)


def _library_ids(library: Sequence[CollectionItem], media_type: MediaType) -> set[int]:
    """The IDs Radarr (TMDB) or Sonarr (TVDB) knows the library's titles by."""
    return {
        external
        for item in library
        if (external := item.tmdb_id if media_type is MediaType.MOVIE else item.tvdb_id)
        is not None
    }


def _external_id(title: ArrTitle, media_type: MediaType) -> int | None:
    return title.tmdb_id if media_type is MediaType.MOVIE else title.tvdb_id


def _external_ids(titles: Sequence[ArrTitle], media_type: MediaType) -> set[int]:
    return {
        external
        for title in titles
        if (external := _external_id(title, media_type)) is not None
    }
