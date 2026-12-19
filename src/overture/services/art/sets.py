"""Applying a Mediux Set: one creator's matching art for everything it covers.

A title takes its poster, background and season posters from a Set; a
collection takes its own art and that of its movies. Each slot is filled as if
the image had been chosen for it, so nothing here saves art itself.
"""

lazy import asyncio
lazy from collections import defaultdict
lazy from collections.abc import Iterable, Iterator
lazy from dataclasses import dataclass
lazy from typing import Self

lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
)
lazy from overture.integrations.mediux import (
    MediuxClient,
    MediuxSet,
    mediux_candidate,
)
lazy from overture.integrations.mediux_wire import (
    CollectionSet,
    MediuxImage,
    SetRecord,
    SetTitle,
    ShowSet,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.art import SaveArtRequest, SaveCollectionArtRequest
lazy from overture.schemas.art_sets import (
    ArtSetAppliedResponse,
    ArtSetPiece,
    ArtSetResponse,
    ArtSetsResponse,
    ArtSetSummary,
)
lazy from overture.services.art.candidates import CandidatePolicy, mediux_title
lazy from overture.services.art.service import ArtChoice, ArtService
lazy from overture.services.art.targets import target_label
lazy from overture.services.items.library import require_item
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.failures import Failure, attempt

_GONE = "Mediux no longer has this Set"


def _unselected(art_set: ArtSetResponse) -> list[ArtSetPiece]:
    return [piece for piece in art_set.pieces if not piece.selected]


def _summary(kind: CatalogMediaType, record: SetRecord) -> ArtSetSummary:
    return ArtSetSummary(
        kind=kind,
        set_id=record.id,
        title=record.title,
        creator=record.creator.username,
        language=None if record.language == "xx" else record.language,
        downloads=record.download_count,
    )


class ArtSets:
    """List, show and apply the Sets that cover a title or a collection."""

    def __init__(
        self, *, database: Database, mediux: MediuxClient, art: ArtService
    ) -> None:
        self._database = database
        self._mediux = mediux
        self._art = art

    async def for_item(self, item_id: int) -> ArtSetsResponse:
        """Return the Sets with art for a title."""
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
        return await self._list(item)

    async def for_collection(self, collection_id: int) -> ArtSetsResponse:
        """Return the Sets made for a collection."""
        return await self._list(await self._collection(collection_id))

    async def of_item(
        self, item_id: int, kind: CatalogMediaType, set_id: int
    ) -> ArtSetResponse:
        """Return the slots of a title, and its seasons, a Set fills.

        Raises:
            NotFoundError: When the Set is gone, or has nothing for the title.
        """
        policy = await self._policy()
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            seasons = await SeasonRepository(db).list_tracked_for_item(item_id)
        contents, mediux_id = await asyncio.gather(
            self._mediux.set_contents(set_id, kind),
            self._mediux.find(mediux_title(item)),
        )
        if contents is None:
            raise NotFoundError(_GONE)
        held = next(
            (title for title in _titles(contents) if title.id == mediux_id), None
        )
        if held is None:
            raise NotFoundError("This Set has no art for the title")
        fitter = _Fitter(contents.creator.username, policy)
        pieces = list(fitter.title(_Owner.of(item), held))
        if isinstance(contents, ShowSet):
            posters = {
                season.season_number: season.poster for season in contents.show.seasons
            }
            for season in seasons:
                pieces += fitter.image(
                    _Owner.of(item, season),
                    ArtType.SEASON_POSTER,
                    posters.get(season.season_num),
                )
        return _response(kind, contents, pieces)

    async def of_collection(self, collection_id: int, set_id: int) -> ArtSetResponse:
        """Return the slots of a collection, and its movies, a Set fills.

        Raises:
            NotFoundError: When the Set is gone, or is another collection's.
        """
        policy = await self._policy()
        row = await self._collection(collection_id)
        contents, mediux_id = await asyncio.gather(
            self._mediux.set_contents(set_id, CatalogMediaType.COLLECTION),
            self._mediux.find(mediux_title(row)),
        )
        if contents is None:
            raise NotFoundError(_GONE)
        if not isinstance(contents, CollectionSet) or (
            contents.collection.id != mediux_id
        ):
            raise NotFoundError("This Set has no art for the collection")
        fitter = _Fitter(contents.creator.username, policy)
        pieces = list(fitter.title(_Owner(row, row.title), contents.collection))
        movies = await self._movies(row)
        for held in contents.collection.movies:
            for movie in movies.get(held.id, ()):
                pieces += fitter.title(_Owner.of(movie), held)
        return _response(CatalogMediaType.COLLECTION, contents, pieces)

    async def apply_to_item(
        self, item_id: int, kind: CatalogMediaType, set_id: int
    ) -> ArtSetAppliedResponse:
        """Choose a Set's art for a title and its seasons."""
        result = ArtSetAppliedResponse(applied=0)
        art_set = await self.of_item(item_id, kind, set_id)
        await self._fill_titles(_unselected(art_set), result)
        return result

    async def apply_to_collection(
        self, collection_id: int, set_id: int
    ) -> ArtSetAppliedResponse:
        """Choose a Set's art for a collection and its movies.

        A slot that fails leaves the others to be filled, and says why.
        """
        result = ArtSetAppliedResponse(applied=0)
        pieces = _unselected(await self.of_collection(collection_id, set_id))
        for piece in pieces:
            if piece.item_id is not None:
                continue
            style = (
                CollectionPosterStyle.INDIVIDUAL
                if piece.art_type is ArtType.POSTER
                else None
            )
            saved = await attempt(
                f"Applying a Set to {piece.target}",
                self._art.collections.save(
                    collection_id,
                    piece.art_type,
                    SaveCollectionArtRequest(url=piece.art.url, poster_style=style),
                ),
            )
            if isinstance(saved, Failure):
                result.errors.append(
                    f"{piece.target} {piece.art_type.label}: {saved.reason}"
                )
            else:
                result.applied += 1
        await self._fill_titles(pieces, result)
        return result

    async def _fill_titles(
        self, pieces: Iterable[ArtSetPiece], result: ArtSetAppliedResponse
    ) -> None:
        """Choose the *pieces* for titles, each title's together."""
        by_title: defaultdict[int, list[ArtSetPiece]] = defaultdict(list)
        for piece in pieces:
            if piece.item_id is not None:
                by_title[piece.item_id].append(piece)
        for item_id, held in by_title.items():
            choices = [
                ArtChoice(
                    piece.art_type,
                    SaveArtRequest(
                        url=piece.art.url,
                        width=piece.art.width,
                        height=piece.art.height,
                    ),
                    piece.season_id,
                )
                for piece in held
            ]
            saved = await attempt(
                f"Applying a Set to {held[0].target}",
                self._art.save_each(item_id, choices),
            )
            if isinstance(saved, Failure):
                result.errors.append(f"{held[0].target}: {saved.reason}")
            else:
                result.applied += len(held)

    async def _list(self, owner: MediaItem | MediaCollection) -> ArtSetsResponse:
        policy = await self._policy()
        title = mediux_title(owner)
        listed = await self._mediux.sets(title, policy.art_language_filter)
        return ArtSetsResponse(
            sets=[
                _summary(
                    CatalogMediaType.COLLECTION if found.collection else title.family,
                    found.record,
                )
                for found in listed
            ]
        )

    async def _policy(self) -> CandidatePolicy:
        async with self._database.read_session() as db:
            policy = CandidatePolicy.of(await get_app_settings(db))
        if not policy.mediux_art:
            raise ConflictError("Mediux is turned off in Settings")
        return policy

    async def _collection(self, collection_id: int) -> MediaCollection:
        async with self._database.read_session() as db:
            row = await CollectionRepository(db).get_listed(collection_id)
        if row is None:
            raise NotFoundError("Collection not found")
        return row

    async def _movies(self, row: MediaCollection) -> dict[int, list[MediaItem]]:
        """The collection's movies in the library, by Mediux's ID.

        A movie stored as two titles has its art chosen for both.
        """
        async with self._database.read_session() as db:
            movies = await MediaItemRepository(db).list_franchise_members(
                stored_id(row), row.tmdb_collection_id
            )
        found: defaultdict[int, list[MediaItem]] = defaultdict(list)
        ids = await asyncio.gather(
            *(self._mediux.find(mediux_title(movie)) for movie in movies)
        )
        for movie, mediux_id in zip(movies, ids, strict=True):
            if mediux_id is not None:
                found[mediux_id].append(movie)
        return found


def _titles(contents: MediuxSet) -> tuple[SetTitle, ...]:
    """The movies or the show a Set has art for."""
    if isinstance(contents, CollectionSet):
        return contents.collection.movies
    return (contents.show if isinstance(contents, ShowSet) else contents.movie,)


@dataclass(frozen=True, slots=True)
class _Owner:
    """Who holds the slots a Set's art goes into."""

    row: MediaItem | Season | MediaCollection
    label: str
    item_id: int | None = None
    season_id: int | None = None

    @classmethod
    def of(cls, item: MediaItem, season: Season | None = None) -> Self:
        """A title, or one of its seasons."""
        return cls(
            season or item,
            target_label(item, season=season),
            item_id=stored_id(item),
            season_id=season.id if season else None,
        )


@dataclass(frozen=True, slots=True)
class _Fitter:
    """Fits a Set's images to slots, leaving out those Overture would not take."""

    creator: str
    policy: CandidatePolicy

    def title(self, owner: _Owner, held: SetTitle) -> Iterator[ArtSetPiece]:
        """The poster and background the Set has for *owner*."""
        yield from self.image(owner, ArtType.POSTER, held.poster)
        yield from self.image(owner, ArtType.BACKGROUND, held.backdrop)

    def image(
        self, owner: _Owner, art_type: ArtType, image: MediuxImage | None
    ) -> Iterator[ArtSetPiece]:
        """The *image* for one slot, if the Set has one for it."""
        if image is None:
            return
        art = mediux_candidate(image, self.creator, art_type)
        if art is None or not self.policy.accepts(art, art_type):
            return
        yield ArtSetPiece(
            target=owner.label,
            art_type=art_type,
            item_id=owner.item_id,
            season_id=owner.season_id,
            art=art,
            selected=read_asset(owner.row, art_type.server_asset).url == art.url,
        )


def _response(
    kind: CatalogMediaType, record: SetRecord, pieces: Iterable[ArtSetPiece]
) -> ArtSetResponse:
    return ArtSetResponse(**_summary(kind, record).model_dump(), pieces=list(pieces))
