"""Applying a Mediux Set: one creator's matching art for everything it covers.

A show takes its poster, background and season posters from a Set; a franchise
takes its collection's art and that of its movies, whichever of them the Set is
opened from. Each slot is filled as if the image had been chosen for it, so
nothing here saves art itself.
"""

lazy import asyncio
lazy from collections import defaultdict
lazy from collections.abc import Collection, Iterator, Sequence
lazy from dataclasses import dataclass, field
lazy from typing import Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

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
lazy from overture.services.art.collection_art import chosen_poster_style
lazy from overture.services.art.service import ArtChoice, ArtService
lazy from overture.services.art.targets import target_label
lazy from overture.services.items.library import require_item
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.failures import Failure, attempt

_GONE = "Mediux no longer has this Set"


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
        """Return what a Set fills: the title's slots, or its franchise's.

        Raises:
            NotFoundError: When the Set is gone, or has nothing for the title.
        """
        policy = await self._policy()
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            if kind is CatalogMediaType.COLLECTION:
                holders = await _franchise(db, item.tmdb_collection_id)
                # A movie TMDB has placed in no collection still takes its own.
                if all(movie.id != item.id for movie in holders.titles):
                    holders.titles.append(item)
            else:
                holders = _Holders([item])
            holders.seasons = await SeasonRepository(db).list_tracked_for_item(item_id)
        return await self._contents(kind, set_id, holders, policy)

    async def of_collection(self, collection_id: int, set_id: int) -> ArtSetResponse:
        """Return what a Set fills: the collection's slots and its movies'.

        Raises:
            NotFoundError: When the Set is gone, or is another collection's.
        """
        policy = await self._policy()
        row = await self._collection(collection_id)
        async with self._database.read_session() as db:
            holders = await _franchise(
                db, row.tmdb_collection_id, member_of=collection_id
            )
        return await self._contents(
            CatalogMediaType.COLLECTION, set_id, holders, policy
        )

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
            self._art.collections.save(
                collection_id,
                art_type,
                SaveCollectionArtRequest(url=piece.art.url, poster_style=style),
            ),
        )
        if isinstance(saved, Failure):
            result.errors.append(f"{piece.target} {art_type.label}: {saved.reason}")
        else:
            result.applied += 1

    async def _fill_title(
        self, item_id: int, pieces: list[ArtSetPiece], result: ArtSetAppliedResponse
    ) -> None:
        """Choose the *pieces* for a title and its seasons together."""
        choices = [
            ArtChoice(
                piece.slot.art_type,
                SaveArtRequest(
                    url=piece.art.url, width=piece.art.width, height=piece.art.height
                ),
                piece.slot.season_id,
            )
            for piece in pieces
        ]
        saved = await attempt(
            f"Applying a Set to {pieces[0].target}",
            self._art.save_each(item_id, choices),
        )
        if isinstance(saved, Failure):
            result.errors.append(f"{pieces[0].target}: {saved.reason}")
        else:
            result.applied += len(pieces)

    async def _contents(
        self,
        kind: CatalogMediaType,
        set_id: int,
        holders: _Holders,
        policy: CandidatePolicy,
    ) -> ArtSetResponse:
        """Fit a Set's images to the *holders* in the library.

        Raises:
            NotFoundError: When the Set is gone, or has nothing for any of them.
        """
        rows = [*holders.collections, *holders.titles]
        contents, ids = await asyncio.gather(
            self._mediux.set_contents(set_id, kind),
            asyncio.gather(*(self._mediux.find(mediux_title(row)) for row in rows)),
        )
        if contents is None:
            raise NotFoundError(_GONE)
        fitter = _Fitter(contents.creator.username, policy)
        # A movie stored as two titles has its art chosen for both.
        owners: defaultdict[tuple[bool, int], list[_Owner]] = defaultdict(list)
        for row, mediux_id in zip(rows, ids, strict=True):
            if mediux_id is not None:
                owner = _Owner.of(row)
                owners[owner.collection_id is not None, mediux_id].append(owner)
        pieces: list[ArtSetPiece] = []
        absent = 0
        known = False
        for is_collection, held in _titles(contents):
            found = owners.get((is_collection, held.id), [])
            known = known or bool(found)
            if not found:
                absent += sum(
                    image is not None for image in (held.poster, held.backdrop)
                )
            for owner in found:
                pieces += fitter.title(owner, held)
        if not known:
            raise NotFoundError("This Set has no art for anything in the library")
        if isinstance(contents, ShowSet):
            [show] = holders.titles
            seasons = {season.season_num: season for season in holders.seasons}
            for held in contents.show.seasons:
                if held.poster is None:
                    continue
                if (season := seasons.get(held.season_number)) is None:
                    absent += 1
                    continue
                pieces += fitter.image(
                    _Owner.of(show, season), ArtType.SEASON_POSTER, held.poster
                )
        return ArtSetResponse(
            **_summary(kind, contents).model_dump(), pieces=pieces, absent=absent
        )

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


@dataclass(slots=True)
class _Holders:
    """What in the library a Set can give art to."""

    titles: list[MediaItem]
    collections: list[MediaCollection] = field(default_factory=list[MediaCollection])
    #: The seasons of the only title, when it is a show.
    seasons: Sequence[Season] = ()


async def _franchise(
    db: AsyncSession, tmdb_id: int | None, *, member_of: int | None = None
) -> _Holders:
    """The movies and managed collections of a TMDB collection."""
    if tmdb_id is None:
        return _Holders([])
    return _Holders(
        await MediaItemRepository(db).list_franchise(tmdb_id, member_of),
        await CollectionRepository(db).list_managed_franchise(tmdb_id),
    )


def _titles(contents: MediuxSet) -> Iterator[tuple[bool, SetTitle]]:
    """What a Set has art for, each with whether it is the collection."""
    if isinstance(contents, CollectionSet):
        yield True, contents.collection
        for movie in contents.collection.movies:
            yield False, movie
    else:
        yield False, contents.show if isinstance(contents, ShowSet) else contents.movie


@dataclass(frozen=True, slots=True)
class _Owner:
    """Who holds the slots a Set's art goes into."""

    row: MediaItem | Season | MediaCollection
    label: str
    item_id: int | None = None
    season_id: int | None = None
    collection_id: int | None = None

    @classmethod
    def of(cls, row: MediaItem | MediaCollection, season: Season | None = None) -> Self:
        """A collection, a title, or one of the title's seasons."""
        if isinstance(row, MediaCollection):
            return cls(row, row.title, collection_id=stored_id(row))
        return cls(
            season or row,
            target_label(row, season=season),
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
        art = mediux_candidate(image, self.creator, art_type)
        if art is None or not self.policy.accepts(art, art_type):
            return
        yield ArtSetPiece(
            target=owner.label,
            slot=ArtSetSlot(
                art_type=art_type,
                item_id=owner.item_id,
                season_id=owner.season_id,
                collection_id=owner.collection_id,
            ),
            art=art,
            selected=read_asset(owner.row, art_type.server_asset).url == art.url,
        )
