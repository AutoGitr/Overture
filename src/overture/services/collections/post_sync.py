"""What a sync does beyond membership, as independent steps.

Each step decides from the synced collection whether it applies, so a new
step is a new :class:`PostSyncStep`, not a change to the sync itself.
"""

lazy from collections.abc import Sequence
lazy from contextlib import suppress
lazy from dataclasses import dataclass
lazy from typing import ClassVar, Protocol, override

lazy from overture.collection_rules.formats import (
    InvalidFormatError,
    format_arr_tag,
    format_member_tag,
)
lazy from overture.db.ledger import missing_deliveries, read_asset, selection
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtSource,
    ArtType,
    CollectionKind,
    ServerAsset,
)
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import ArtCandidate, SaveCollectionArtRequest
lazy from overture.schemas.collections import (
    CollectionRequest,
    SetCollectionThemeRequest,
)
lazy from overture.services.art.collection_art import (
    CollectionArtService,
    chosen_poster_style,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.effective import (
    CollectionPolicy,
    resolve_policy,
)
lazy from overture.services.collections.access import (
    CollectionAccess,
    catalog_collections,
)
lazy from overture.services.collections.arr_requests import CollectionArr
lazy from overture.services.collections.member_effects import MemberEffects
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.failures import Failure, attempt


@dataclass(slots=True, frozen=True)
class SyncedCollection:
    """A collection whose members were just synced, with what its steps read."""

    row: MediaCollection
    policy: CollectionPolicy
    members: list[CollectionItem]
    #: The collection's libraries on Plex servers, which keep labels and Home rows.
    plex_libraries: frozenset[str]

    @property
    def collection_id(self) -> int:
        """The collection's ID."""
        return stored_id(self.row)

    @property
    def on_server(self) -> bool:
        """Whether a media server holds a copy of the collection."""
        return bool(self.row.copies)

    @property
    def plex(self) -> bool:
        """Whether a Plex server holds any of the collection's libraries."""
        return bool(self.plex_libraries)


class PostSyncStep(Protocol):
    """One thing a sync does after membership, whatever the other steps do."""

    #: What the sync names the step by when it fails.
    name: ClassVar[str]

    def applies(self, synced: SyncedCollection) -> bool:
        """Return whether the step has anything to do for *synced*."""
        ...

    async def run(self, synced: SyncedCollection) -> None:
        """Do the step for *synced*."""
        ...


class AutoAssets(PostSyncStep):
    """Match or generate art, and match the catalog's theme.

    A slot with no art chosen gets what the policy's Automatic art says: the
    best art of the first source in its order that has any (OvertureDB's
    catalog art, or TMDB's art of the franchise or a listed person), or art
    generated in the policy's style once ``generate`` comes, a poster with the
    title and a background without. A collection that needs no background gets
    none, one that needs no theme no automatic theme, and a separator's poster
    is always generated. Art generated earlier is generated again when the
    title or group it shows changed.
    """

    name = "Automatic assets"

    def __init__(
        self,
        *,
        access: CollectionAccess,
        art: CollectionArtService,
        themes: CollectionThemes,
    ) -> None:
        self._access = access
        self._art = art
        self._themes = themes

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return synced.on_server

    @override
    async def run(self, synced: SyncedCollection) -> None:
        row, policy = synced.row, synced.policy
        collection_id = synced.collection_id
        for art_type in ITEM_ART_TYPES:
            asset = read_asset(row, art_type.server_asset)
            # A copy without the content: new, or showing another image.
            lacking = bool(missing_deliveries(asset))
            if asset.generated_style is not None:
                await self._art.regenerate(collection_id, art_type, resend=lacking)
            elif selection(asset) is not None:
                if lacking:
                    await self._art.reupload(collection_id, art_type)
            elif art_type is ArtType.BACKGROUND and not policy.backgrounds:
                continue
            elif art_type is ArtType.POSTER and row.kind is CollectionKind.SEPARATOR:
                await self._generate(synced, art_type)
            else:
                await self._automatic(synced, art_type)
        await self._theme(synced)

    async def _automatic(self, synced: SyncedCollection, art_type: ArtType) -> None:
        """Fill the slot from the first of the policy's sources that gives art."""
        order = synced.policy.auto_art
        found = (
            (await self._art.found(synced.collection_id, art_type)).sources
            if any(source.art_source for source in order)
            else {}
        )
        for source in order:
            if (catalog := source.art_source) is None:
                await self._generate(synced, art_type)
                return
            if candidate := self._taken(synced, catalog, found.get(catalog, [])):
                await self._art.apply(
                    synced.collection_id,
                    art_type,
                    SaveCollectionArtRequest(
                        url=candidate.url,
                        poster_style=chosen_poster_style(art_type, candidate),
                    ),
                )
                return

    async def _generate(self, synced: SyncedCollection, art_type: ArtType) -> None:
        """Generate the slot's art in the policy's style, as its policy titles it."""
        await self._art.apply(
            synced.collection_id,
            art_type,
            SaveCollectionArtRequest(
                generated=synced.policy.generated_style,
                title_only=art_type is ArtType.POSTER
                and synced.policy.generated_title_only,
            ),
        )

    @staticmethod
    def _taken(
        synced: SyncedCollection, source: ArtSource, candidates: list[ArtCandidate]
    ) -> ArtCandidate | None:
        """The best of a source's art the policy takes.

        OvertureDB offers each of its posters, the policy's styles first in its
        order; only those styles are taken.
        """
        return next(
            (
                candidate
                for candidate in candidates
                if source is not ArtSource.OVERTUREDB
                or candidate.poster_style is None
                or candidate.poster_style in synced.policy.overturedb_posters
            ),
            None,
        )

    async def _theme(self, synced: SyncedCollection) -> None:
        row, policy = synced.row, synced.policy
        theme = read_asset(row, ServerAsset.THEME)
        if theme.youtube_id:
            # A copy without the theme: new, replaced, or a Jellyfin folder
            # without the file, such as one made before its path was set.
            if missing_deliveries(theme) and self._themes.unavailable() is None:
                await self._themes.queue(
                    synced.collection_id,
                    SetCollectionThemeRequest(youtube_id=theme.youtube_id),
                )
            return
        if not (policy.themes and policy.auto_match_theme and row.tmdb_collection_id):
            return
        async with self._access.database.read_session() as session:
            catalog = await catalog_collections(session, {row.tmdb_collection_id})
        entry = catalog.get(row.tmdb_collection_id)
        if entry and entry.youtube_id_overturedb and self._themes.unavailable() is None:
            await self._themes.queue(
                synced.collection_id,
                SetCollectionThemeRequest(youtube_id=entry.youtube_id_overturedb),
            )


class MemberMark(PostSyncStep, Protocol):
    """Mark the members for other apps.

    Collections whose marks render alike share the mark, so it goes on the
    members of all of them and none takes it from another's members.
    """

    _access: CollectionAccess

    def mark(self, row: MediaCollection, policy: CollectionPolicy) -> str:
        """The mark *row*'s members take; empty for none.

        Raises:
            InvalidFormatError: When its template renders none.
        """
        ...

    async def sharing(self, synced: SyncedCollection, mark: str) -> list[int]:
        """The IDs of the other managed collections giving their members *mark*."""
        async with self._access.database.read_session() as session:
            defaults = await get_app_settings(session)
            rows = await CollectionRepository(session).list_listed()
        sharing: list[int] = []
        for row in rows:
            if row.rule is None or row.id == synced.collection_id:
                continue
            # One whose template renders none marks no members.
            with suppress(InvalidFormatError):
                theirs = self.mark(row, resolve_policy(defaults, row.group, row.rule))
                if theirs.casefold() == mark.casefold():
                    sharing.append(stored_id(row))
        return sharing


class MemberLabel(MemberMark):
    """Label the members on Plex, so smart filters and users can find them."""

    name = "Member label"

    def __init__(self, *, access: CollectionAccess, membership: Membership) -> None:
        self._access = access
        self._membership = membership

    @override
    def mark(self, row: MediaCollection, policy: CollectionPolicy) -> str:
        template = policy.member_label
        return (
            format_member_tag(template, title=row.title, group=row.group_name)
            if template
            else ""
        )

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return bool(synced.policy.member_label) and synced.plex and synced.on_server

    @override
    async def run(self, synced: SyncedCollection) -> None:
        label = self.mark(synced.row, synced.policy)
        sharing = await self.sharing(synced, label)
        async with self._access.database.read_session() as session:
            items = CollectionItemRepository(session)
            members = [
                *synced.members,
                *[
                    member
                    for collection_id in sharing
                    for member in await items.members(collection_id)
                ],
            ]
        for part in synced.row.libraries:
            if part.library_id in synced.plex_libraries:
                labelled = {
                    member.id
                    for member in members
                    if member.library_id == part.library_id
                }
                await self._membership.sync_labels(
                    part.library_id, part.media_type, {label: labelled}
                )


class MemberTag(MemberMark):
    """Tag the members in Radarr or Sonarr."""

    name = "Member tag"

    def __init__(
        self,
        *,
        access: CollectionAccess,
        sources: SourceResolver,
        effects: MemberEffects,
    ) -> None:
        self._access = access
        self._sources = sources
        self._effects = effects

    @override
    def mark(self, row: MediaCollection, policy: CollectionPolicy) -> str:
        template = policy.arr_tag
        return (
            format_arr_tag(template, title=row.title, group=row.group_name)
            if template
            else ""
        )

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return bool(synced.policy.arr_tag) and any(
            self._sources.arr(media_type).configured
            for media_type in synced.row.media_types
        )

    @override
    async def run(self, synced: SyncedCollection) -> None:
        tag = self.mark(synced.row, synced.policy)
        sharing = await self.sharing(synced, tag)
        async with self._access.database.read_session() as session:
            members = [
                *synced.members,
                *await CollectionItemRepository(session).members_of(sharing),
            ]
        for media_type in synced.row.media_types:
            if self._sources.arr(media_type).configured:
                await self._effects.tag(
                    media_type,
                    tag,
                    [item for item in members if item.media_type is media_type],
                )


class RequestMissing(PostSyncStep):
    """Ask Radarr or Sonarr for the titles the collection's lists hold."""

    name = "Request missing"

    def __init__(self, *, sources: SourceResolver, arr: CollectionArr) -> None:
        self._sources = sources
        self._arr = arr

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return synced.policy.request_missing and any(
            self._sources.arr(media_type).configured
            for media_type in synced.row.media_types
        )

    @override
    async def run(self, synced: SyncedCollection) -> None:
        done = await self._arr.request_missing(
            synced.collection_id, CollectionRequest()
        )
        if done.errors:
            raise UpstreamError("; ".join(done.errors[:3]))


class HomeOrder(PostSyncStep):
    """Order the library's promoted collections on Plex's Home by Home order."""

    name = "Home order"

    def __init__(self, *, access: CollectionAccess) -> None:
        self._access = access

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return synced.plex and synced.policy.home_order is not None and synced.on_server

    @override
    async def run(self, synced: SyncedCollection) -> None:
        for library_id in synced.plex_libraries:
            await self._order_library(library_id)

    async def _order_library(self, library_id: str) -> None:
        async with self._access.database.read_session() as session:
            defaults = await get_app_settings(session)
            ordered: list[tuple[int, str, str]] = []
            for row in await CollectionRepository(session).list_listed():
                held = next(
                    (
                        part.server_item_id
                        for part in row.libraries
                        if part.library_id == library_id and part.server_item_id
                    ),
                    None,
                )
                if held is None:
                    continue
                policy = resolve_policy(defaults, row.group, row.rule)
                if policy.home_order is not None and (
                    row.visible_home or row.visible_shared or row.visible_library
                ):
                    ordered.append((policy.home_order, row.title.casefold(), held))
        await self._access.servers.smart(library_id).order_hubs(
            library_id, [server_id for _, _, server_id in sorted(ordered)]
        )


class PostSync:
    """Run every applicable step after a sync, recording the ones that fail."""

    def __init__(
        self, *, access: CollectionAccess, steps: Sequence[PostSyncStep]
    ) -> None:
        self._access = access
        self._steps = steps

    async def run(self, collection_id: int) -> list[str]:
        """Run what a sync does beyond membership, each step whatever the others do.

        The collection's assets are placed on the copies it has now, so each
        step delivers to every copy that lacks its content. Returns the steps
        that failed, each with why.
        """
        async with self._access.database.write_session() as session:
            row = await self._access.require(session, collection_id)
            place_collection(row, self._access.provider_registry)
            await apply_needs(session, collections=[row])
            session.add(row)
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            synced = SyncedCollection(
                row=row,
                policy=await self._access.policy(session, row.group, row.rule),
                members=await CollectionItemRepository(session).members(collection_id),
                plex_libraries=frozenset(
                    part.library_id
                    for part in row.libraries
                    if self._access.servers.plex(part.library_id)
                ),
            )
        failures: list[str] = []
        for step in self._steps:
            if not step.applies(synced):
                continue
            done = await attempt(
                f"{step.name} of collection {collection_id}", step.run(synced)
            )
            if isinstance(done, Failure):
                failures.append(f"{step.name} failed: {done.reason}")
        return failures
