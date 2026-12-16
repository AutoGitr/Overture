"""What a sync does beyond membership, as independent steps.

Each step decides from the synced collection whether it applies, so a new
step is a new :class:`PostSyncStep`, not a change to the sync itself.
"""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from typing import ClassVar, Protocol, override

lazy from overture.collection_rules.formats import format_arr_tag, format_member_tag
lazy from overture.db.ledger import missing_deliveries, read_asset, selection
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtSource,
    ArtType,
    CollectionKind,
    MediaType,
    ServerAsset,
    TermKind,
)
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
    TermSelection,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import ArtCandidate, SaveCollectionArtRequest
lazy from overture.schemas.collections import SetCollectionThemeRequest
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
lazy from overture.services.collections.rules import criteria_of
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.failures import Failure, attempt


@dataclass(slots=True, frozen=True)
class SyncedCollection:
    """A collection whose members were just synced, with what its steps read."""

    row: MediaCollection
    rule: CollectionRule | None
    policy: CollectionPolicy
    members: list[CollectionItem]
    settings: AppSettings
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

    def members_of(self, media_type: MediaType) -> list[CollectionItem]:
        """Return the members of *media_type*."""
        return [item for item in self.members if item.media_type is media_type]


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


class MemberLabel(PostSyncStep):
    """Label the members on Plex, so smart filters and users can find them."""

    name = "Member label"

    def __init__(self, *, access: CollectionAccess, membership: Membership) -> None:
        self._access = access
        self._membership = membership

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return bool(synced.policy.member_label) and synced.plex and synced.on_server

    @override
    async def run(self, synced: SyncedCollection) -> None:
        label = format_member_tag(
            synced.policy.member_label or "",
            title=synced.row.title,
            group=synced.row.group_name,
        )
        for part in synced.row.libraries:
            if part.library_id not in synced.plex_libraries:
                continue
            await self._membership.sync_label(
                part.library_id,
                part.media_type,
                label,
                {
                    member.id
                    for member in synced.members
                    if member.library_id == part.library_id
                },
                await self._access.libraries.part_items(
                    part, TermSelection(frozenset({TermKind.LABEL}))
                ),
            )


class MemberTag(PostSyncStep):
    """Tag the members in Radarr or Sonarr.

    Collections whose tags render alike share the tag, so it marks the members
    of all of them and none takes it from another's members.
    """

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
    def applies(self, synced: SyncedCollection) -> bool:
        return bool(synced.policy.arr_tag) and any(
            self._sources.arr(media_type).configured
            for media_type in synced.row.media_types
        )

    @override
    async def run(self, synced: SyncedCollection) -> None:
        tag = _arr_tag(synced.row, synced.policy.arr_tag or "")
        sharing = await self._sharing_members(synced.collection_id, tag)
        for media_type in synced.row.media_types:
            if self._sources.arr(media_type).configured:
                await self._effects.tag(
                    media_type,
                    tag,
                    [
                        *synced.members_of(media_type),
                        *(item for item in sharing if item.media_type is media_type),
                    ],
                )

    async def _sharing_members(
        self, collection_id: int, tag: str
    ) -> list[CollectionItem]:
        """The stored members of the other managed collections with *tag*."""
        async with self._access.database.read_session() as session:
            repo = CollectionRepository(session)
            defaults = await get_app_settings(session)
            sharing = [
                stored_id(row)
                for row in await repo.list_listed()
                if row.id != collection_id
                and row.rule is not None
                and (template := resolve_policy(defaults, row.group, row.rule).arr_tag)
                and _arr_tag(row, template) == tag
            ]
            return await CollectionItemRepository(session).members_of(sharing)


def _arr_tag(row: MediaCollection, template: str) -> str:
    return format_arr_tag(template, title=row.title, group=row.group_name)


class RequestMissing(PostSyncStep):
    """Ask Radarr or Sonarr for the titles the collection's lists hold."""

    name = "Request missing"

    def __init__(
        self,
        *,
        access: CollectionAccess,
        sources: SourceResolver,
        arr: CollectionArr,
    ) -> None:
        self._access = access
        self._sources = sources
        self._arr = arr

    @override
    def applies(self, synced: SyncedCollection) -> bool:
        return (
            synced.policy.request_missing
            and synced.rule is not None
            and any(
                self._sources.arr(media_type).configured
                for media_type in synced.row.media_types
            )
        )

    @override
    async def run(self, synced: SyncedCollection) -> None:
        for part in synced.row.libraries:
            if self._sources.arr(part.media_type).configured:
                await self._arr.request(
                    part.media_type,
                    criteria_of(part),
                    await self._access.libraries.part_items(part),
                    synced.settings,
                )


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
            repo = CollectionRepository(session)
            ordered: list[tuple[int, str, str]] = []
            for row in await repo.list_listed():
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
                policy = await self._access.policy(session, row.group, row.rule)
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

    async def run(self, collection_id: int) -> None:
        """Run what a sync does beyond membership, each step whatever the others do.

        The collection's assets are placed on the copies it has now, so each
        step delivers to every copy that lacks its content. Members are already
        synced, so a failed step is recorded on the rule and reported rather
        than undone.
        """
        async with self._access.database.write_session() as session:
            row = await self._access.require(session, collection_id)
            place_collection(row, self._access.provider_registry)
            await apply_needs(session, collections=[row])
            session.add(row)
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            rule = row.rule
            synced = SyncedCollection(
                row=row,
                rule=rule,
                policy=await self._access.policy(session, row.group, rule),
                members=await CollectionItemRepository(session).members(collection_id),
                settings=await get_app_settings(session),
                plex_libraries=frozenset(
                    part.library_id
                    for part in row.libraries
                    if self._access.servers.configured(part.server_id)
                    and self._access.servers.plex(part.library_id)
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
        if not failures:
            return
        message = "Members synced; " + "; ".join(failures)
        async with self._access.database.write_session() as session:
            saved = await CollectionRepository(session).rule(collection_id)
            if saved is not None:
                saved.last_error = message
                session.add(saved)
        await self._access.updated(collection_id, titles=False)
        raise UpstreamError(message)
