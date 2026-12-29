"""Missing titles of a collection's lists, and requesting them from Radarr or Sonarr."""

lazy from collections import Counter
lazy from collections.abc import Collection, Iterable, Sequence

lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.domain import ARR_ADDED_TAG, MediaType
lazy from overture.integrations.arr import ArrClient, ArrRequest, ArrTitle
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.repositories.collection_items import CollectionItem
lazy from overture.schemas.collections import (
    ArrTagRead,
    CollectionArrOptions,
    CollectionMissing,
    CollectionMissingTitle,
    CollectionRequest,
    CollectionRequestResult,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.rules import criteria_of
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.utils.errors import InvalidRequestError, OvertureError, UpstreamError

#: Missing titles the panel lists for a library, each looked up on TMDB once.
MISSING_LIMIT = 100


class CollectionArr:
    """Radarr and Sonarr as collections use them: tags, options and requests."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        sources: SourceResolver,
        tmdb: TMDBClient,
    ) -> None:
        self._access = access
        self._sources = sources
        self._tmdb = tmdb

    def configured_for(self, media_types: Collection[MediaType]) -> bool:
        """Whether Radarr or Sonarr is set up for any of *media_types*."""
        return any(self._sources.arr(each).configured for each in media_types)

    async def tags(self, media_type: MediaType) -> list[ArrTagRead]:
        """Return the tags configured in Radarr for movies, in Sonarr for shows."""
        return await self._sources.arr(media_type).list_tags()

    async def options(self, media_type: MediaType) -> CollectionArrOptions:
        """The quality profiles Radarr or Sonarr offers."""
        return CollectionArrOptions(
            quality_profiles=await self._sources.arr(media_type).quality_profiles()
        )

    def _lists(self, row: MediaCollection) -> list[CollectionLibrary]:
        """The libraries the collection selects from, on the configured servers."""
        return [
            part
            for part in row.libraries
            if part.criteria is not None
            and self._access.provider_registry.find(part.server_id) is not None
        ]

    async def missing(self, collection_id: int) -> CollectionMissing:
        """Titles the collection's lists hold that its libraries lack.

        Each title is named from TMDB, so none are listed without a TMDB token.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
        result = CollectionMissing(
            titles=[], requestable=self.configured_for(row.media_types)
        )
        if row.rule is None or not self._access.app_config.tmdb_configured:
            return result
        found: dict[tuple[MediaType, int], CollectionMissingTitle] = {}
        for part in self._lists(row):
            media_type = part.media_type
            ids = await self._missing_ids(
                part, await self._access.libraries.part_items(part)
            )
            result.truncated |= len(ids) > MISSING_LIMIT
            arr = self._sources.arr(media_type)
            held = (
                _external_ids(await arr.titles(), media_type)
                if arr.configured
                else set[int]()
            )
            for tmdb_id in ids[:MISSING_LIMIT]:
                details = await self._tmdb.get_details(media_type, tmdb_id)
                if details is None:
                    continue
                external = tmdb_id if media_type is MediaType.MOVIE else details.tvdb_id
                found[media_type, tmdb_id] = CollectionMissingTitle(
                    tmdb_id=tmdb_id,
                    title=details.title,
                    year=details.year,
                    poster_url=details.poster_url,
                    media_type=media_type,
                    requested=external in held,
                    requestable=arr.configured,
                )
        result.titles = list(found.values())
        return result

    async def _missing_ids(
        self, part: CollectionLibrary, items: Sequence[CollectionItem]
    ) -> list[int]:
        """TMDB IDs the library's lists hold and its *items* lack, in list order."""
        have = {item.tmdb_id for item in items}
        listed = [
            tmdb_id
            for source in criteria_of(part).listing_sources()
            for tmdb_id in await self._sources.tmdb_ids(source, part.media_type)
            if tmdb_id not in have
        ]
        return list(dict.fromkeys(listed))

    async def request_missing(
        self, collection_id: int, body: CollectionRequest
    ) -> CollectionRequestResult:
        """Ask Radarr or Sonarr for missing titles, or for the chosen ones.

        A library whose titles cannot be requested leaves the others to go on.

        Raises:
            OvertureError: When nothing could be requested and something failed.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            settings = await get_app_settings(session)
        chosen = {
            media_type: [
                t.tmdb_id for t in body.titles or () if t.media_type is media_type
            ]
            for media_type in row.media_types
        }
        failure: OvertureError | None = None
        result = CollectionRequestResult()
        for part in self._lists(row):
            tmdb_ids: list[int] | None = None
            if body.titles is not None:
                # A title is requested once, however many libraries could hold it.
                tmdb_ids = chosen.pop(part.media_type, None)
                if not tmdb_ids:
                    continue
            elif not self._sources.arr(part.media_type).configured:
                continue
            try:
                done = await self._request(part, tmdb_ids, settings)
            except OvertureError as exc:
                failure = failure or exc
                result.errors.append(str(exc))
                continue
            result.requested += done.requested
            result.present += done.present
            result.errors += done.errors
        if result.errors and not result.requested:
            raise failure or UpstreamError("; ".join(result.errors[:3]))
        return result

    async def _request(
        self, part: CollectionLibrary, tmdb_ids: list[int] | None, settings: AppSettings
    ) -> CollectionRequestResult:
        """Add the given titles, or every missing one, for one library.

        Each goes to the root folder holding most of the library's titles there,
        with the configured profile, and carries :data:`ARR_ADDED_TAG`, so
        Radarr and Sonarr show which titles Overture requested.
        """
        media_type = part.media_type
        library = await self._access.libraries.part_items(part)
        if tmdb_ids is None:
            tmdb_ids = await self._missing_ids(part, library)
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
        wanted = _external_ids(members, media_type)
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
        await arr.root_folders(), titles, _external_ids(library, media_type), media_type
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


def _external_id(title: ArrTitle | CollectionItem, media_type: MediaType) -> int | None:
    """The ID Radarr (TMDB) or Sonarr (TVDB) knows a title by."""
    return title.tmdb_id if media_type is MediaType.MOVIE else title.tvdb_id


def _external_ids(
    titles: Iterable[ArrTitle | CollectionItem], media_type: MediaType
) -> set[int]:
    return {
        external
        for title in titles
        if (external := _external_id(title, media_type)) is not None
    }
