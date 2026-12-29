"""Applying a Mediux Set: one creator's matching art for everything it covers.

A show takes its poster, background and season posters from a Set; a franchise
takes its collections' art and that of its movies, whichever of them the Set is
opened from. One for a movie Overture does not store stores it, as choosing art
for a TMDB search result does. Each slot is filled as if the image had been
chosen for it, so nothing here saves art itself.
"""

lazy import asyncio
lazy from collections import defaultdict
lazy from collections.abc import Collection, Iterator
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
    MediaType,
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
    ArtSetSlot,
    ArtSetsResponse,
    ArtSetSummary,
)
lazy from overture.services.art.candidates import CandidatePolicy, mediux_title
lazy from overture.services.art.collection_art import (
    CollectionArtService,
    chosen_poster_style,
)
lazy from overture.services.art.service import ArtChoice, ArtService
lazy from overture.services.downloads.targets import target_label
lazy from overture.services.items.library import require_item
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.failures import Failure, attempt


def _summary(kind: CatalogMediaType, record: SetRecord) -> ArtSetSummary:
    return ArtSetSummary(
        kind=kind,
        set_id=record.id,
        title=record.title,
        creator=record.creator.username,
        language=None if record.language == "xx" else record.language,
        downloads=record.download_count,
    )


def _response(
    kind: CatalogMediaType, contents: MediuxSet, pieces: list[ArtSetPiece], absent: int
) -> ArtSetResponse:
    return ArtSetResponse(
        **_summary(kind, contents).model_dump(), pieces=pieces, absent=absent
    )


def _choice(piece: ArtSetPiece) -> SaveArtRequest:
    return SaveArtRequest(
        url=piece.art.url, width=piece.art.width, height=piece.art.height
    )


def _record(
    saved: object, target: str, count: int, result: ArtSetAppliedResponse
) -> None:
    """Count *count* slots of *target* as filled, or say why they are not."""
    if isinstance(saved, Failure):
        result.errors.append(f"{target}: {saved.reason}")
    else:
        result.applied += count


class ArtSets:
    """List, show and apply the Sets that cover a title or a collection."""

    def __init__(
        self,
        *,
        database: Database,
        mediux: MediuxClient,
        art: ArtService,
        collection_art: CollectionArtService,
        tmdb_items: TmdbItemsService,
    ) -> None:
        self._database = database
        self._mediux = mediux
        self._art = art
        self._collection_art = collection_art
        self._tmdb_items = tmdb_items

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
        """Return what a Set holds for a title, or for its whole franchise.

        Raises:
            NotFoundError: When the Set is gone, or is another title's.
        """
        policy = await self._policy()
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            seasons = await SeasonRepository(db).of_items([item_id], tracked=True)
        contents, mediux_id = await asyncio.gather(
            self._contents(kind, set_id), self._mediux.find(mediux_title(item))
        )
        if isinstance(contents, CollectionSet):
            return await self._franchise(contents, policy, opened=(mediux_id, item))
        is_show = isinstance(contents, ShowSet)
        held = contents.show if is_show else contents.movie
        if held.id != mediux_id:
            raise NotFoundError("This Set has no art for the title")
        fitter = _Fitter(contents.creator.username, policy)
        pieces = [*fitter.title(_Owner.of(item), held)]
        absent = 0
        if is_show:
            by_number = {season.season_num: season for season in seasons}
            for part in contents.show.seasons:
                if season := by_number.get(part.season_number):
                    pieces += fitter.image(
                        _Owner.of(item, season), ArtType.SEASON_POSTER, part.poster
                    )
                elif part.poster is not None:
                    absent += 1
        return _response(kind, contents, pieces, absent)

    async def of_collection(self, collection_id: int, set_id: int) -> ArtSetResponse:
        """Return what a Set holds for a collection and its movies.

        Raises:
            NotFoundError: When the Set is gone, or is another collection's.
        """
        policy = await self._policy()
        row = await self._collection(collection_id)
        contents = await self._contents(CatalogMediaType.COLLECTION, set_id)
        if (
            not isinstance(contents, CollectionSet)
            or contents.collection.id != row.tmdb_collection_id
        ):
            raise NotFoundError("This Set has no art for the collection")
        return await self._franchise(contents, policy)

    async def _franchise(
        self,
        contents: CollectionSet,
        policy: CandidatePolicy,
        opened: tuple[int | None, MediaItem] | None = None,
    ) -> ArtSetResponse:
        """Fit a collection's Set to its managed collections and its movies.

        Mediux numbers movies and collections as TMDB does. The *opened* movie
        comes with its Mediux ID, as it may be stored without a TMDB one.
        """
        saga = contents.collection
        async with self._database.read_session() as db:
            collections = await CollectionRepository(db).list_managed_franchise(saga.id)
            stored = await MediaItemRepository(db).movies_by_tmdb_ids(
                [movie.id for movie in saga.movies]
            )
        if opened is not None:
            stored.setdefault(opened[0], [opened[1]])
        fitter = _Fitter(contents.creator.username, policy)
        pieces = [
            piece for row in collections for piece in fitter.title(_Owner.of(row), saga)
        ]
        absent = (
            0
            if collections
            else sum(image is not None for image in (saga.poster, saga.backdrop))
        )
        for movie in saga.movies:
            owners = [_Owner.of(row) for row in stored.get(movie.id, ())]
            for owner in owners or [_Owner.unstored(movie)]:
                pieces += fitter.title(owner, movie)
        return _response(CatalogMediaType.COLLECTION, contents, pieces, absent)

    async def _contents(self, kind: CatalogMediaType, set_id: int) -> MediuxSet:
        contents = await self._mediux.set_contents(set_id, kind)
        if contents is None:
            raise NotFoundError("Mediux no longer has this Set")
        return contents

    async def apply_to_item(
        self,
        item_id: int,
        kind: CatalogMediaType,
        set_id: int,
        slots: Collection[ArtSetSlot],
    ) -> ArtSetAppliedResponse:
        """Choose a Set's art for *slots* of a title or its franchise."""
        return await self._apply(await self.of_item(item_id, kind, set_id), slots)

    async def apply_to_collection(
        self, collection_id: int, set_id: int, slots: Collection[ArtSetSlot]
    ) -> ArtSetAppliedResponse:
        """Choose a Set's art for *slots* of a collection and its movies."""
        return await self._apply(await self.of_collection(collection_id, set_id), slots)

    async def _apply(
        self, art_set: ArtSetResponse, slots: Collection[ArtSetSlot]
    ) -> ArtSetAppliedResponse:
        """Fill the *slots* the Set has art for and that do not select it yet.

        A title or collection that fails leaves the others to be filled, and
        says why.
        """
        wanted = set(slots)
        pieces = [
            piece
            for piece in art_set.pieces
            if piece.slot in wanted and not piece.selected
        ]
        result = ArtSetAppliedResponse(applied=0)
        by_title: defaultdict[int, list[ArtSetPiece]] = defaultdict(list)
        for piece in pieces:
            if piece.slot.tmdb_id is not None:
                await self._fill_unstored(piece.slot.tmdb_id, piece, result)
            if (collection_id := piece.slot.collection_id) is not None:
                await self._fill_collection(collection_id, piece, result)
            if (item_id := piece.slot.item_id) is not None:
                by_title[item_id].append(piece)
        for item_id, chosen in by_title.items():
            await self._fill_title(item_id, chosen, result)
        return result

    async def _fill_collection(
        self, collection_id: int, piece: ArtSetPiece, result: ArtSetAppliedResponse
    ) -> None:
        art_type = piece.slot.art_type
        style = chosen_poster_style(art_type, piece.art)
        saved = await attempt(
            f"Applying a Set to {piece.target}",
            self._collection_art.save(
                collection_id,
                art_type,
                SaveCollectionArtRequest(url=piece.art.url, poster_style=style),
            ),
        )
        _record(saved, f"{piece.target} {art_type.label}", 1, result)

    async def _fill_unstored(
        self, tmdb_id: int, piece: ArtSetPiece, result: ArtSetAppliedResponse
    ) -> None:
        """Choose a *piece* for a movie, which is stored with its first one."""
        art_type = piece.slot.art_type
        saved = await attempt(
            f"Applying a Set to {piece.target}",
            self._tmdb_items.save_art(
                MediaType.MOVIE, tmdb_id, art_type, None, _choice(piece)
            ),
        )
        _record(saved, f"{piece.target} {art_type.label}", 1, result)

    async def _fill_title(
        self, item_id: int, pieces: list[ArtSetPiece], result: ArtSetAppliedResponse
    ) -> None:
        """Choose the *pieces* for a title and its seasons together."""
        choices = [
            ArtChoice(piece.slot.art_type, _choice(piece), piece.slot.season_id)
            for piece in pieces
        ]
        saved = await attempt(
            f"Applying a Set to {pieces[0].target}",
            self._art.save_each(item_id, choices),
        )
        _record(saved, pieces[0].target, len(pieces), result)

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
            row = await CollectionRepository(db).get(collection_id)
        if row is None:
            raise NotFoundError("Collection not found")
        return row


@dataclass(frozen=True, slots=True)
class _Owner:
    """Who holds the slots a Set's art goes into."""

    row: MediaItem | Season | MediaCollection | None
    label: str
    in_library: bool
    item_id: int | None = None
    season_id: int | None = None
    collection_id: int | None = None
    tmdb_id: int | None = None

    @classmethod
    def unstored(cls, movie: SetTitle) -> Self:
        """A movie Overture does not store."""
        return cls(None, movie.title, in_library=False, tmdb_id=movie.id)

    @classmethod
    def of(cls, row: MediaItem | MediaCollection, season: Season | None = None) -> Self:
        """A collection, a title, or one of the title's seasons."""
        if isinstance(row, MediaCollection):
            return cls(row, row.title, in_library=True, collection_id=stored_id(row))
        return cls(
            season or row,
            target_label(row, season=season),
            in_library=row.server_removed_at is None,
            item_id=stored_id(row),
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
        art = mediux_candidate(
            image,
            self.creator,
            art_type,
            of_collection=owner.collection_id is not None,
        )
        if art is None or not self.policy.accepts(art, art_type):
            return
        yield ArtSetPiece(
            target=owner.label,
            slot=ArtSetSlot(
                art_type=art_type,
                item_id=owner.item_id,
                season_id=owner.season_id,
                collection_id=owner.collection_id,
                tmdb_id=owner.tmdb_id,
            ),
            art=art,
            selected=owner.row is not None
            and read_asset(owner.row, art_type.server_asset).url == art.url,
            in_library=owner.in_library,
        )
