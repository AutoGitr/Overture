"""What a sync does beyond membership, as independent steps."""

lazy from collections.abc import Awaitable, Callable, Iterator
lazy from contextlib import suppress
lazy from dataclasses import dataclass

lazy from overture.collection_rules.formats import (
    InvalidFormatError,
    format_arr_tag,
    format_member_tag,
)
lazy from overture.db.ledger import missing_deliveries, read_asset, selection
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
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
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.state import STEP_CHOICES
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

    @property
    def collection_id(self) -> int:
        """The collection's ID."""
        return stored_id(self.row)

    @property
    def on_server(self) -> bool:
        """Whether a media server holds a copy of the collection."""
        return bool(self.row.placed)


#: What a sync does beyond membership, for the collection it synced.
type Step = Callable[[SyncedCollection], Awaitable[None]]


class AutoAssets:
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

    async def run(self, synced: SyncedCollection) -> None:
        """Fill the collection's slots, and send what a copy lacks."""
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
            (await self._art.found(synced.collection_id, art_type)).by_source
            if any(source.art_source for source in order)
            else {}
        )
        for source in order:
            if (catalog := source.art_source) is None:
                await self._generate(synced, art_type)
                return
            if candidate := self._taken(synced, catalog, found.get(catalog, [])):
                await self._art.save(
                    synced.collection_id,
                    art_type,
                    SaveCollectionArtRequest(
                        url=candidate.url,
                        poster_style=chosen_poster_style(art_type, candidate),
                    ),
                    wait=True,
                )
                return

    async def _generate(self, synced: SyncedCollection, art_type: ArtType) -> None:
        """Generate the slot's art in the policy's style, as its policy titles it."""
        await self._art.save(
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
        youtube_id = entry["youtube_id_overturedb"] if entry else None
        if youtube_id and self._themes.unavailable() is None:
            await self._themes.queue(
                synced.collection_id,
                SetCollectionThemeRequest(youtube_id=youtube_id),
            )


def _label(row: MediaCollection, policy: CollectionPolicy) -> str:
    """The label *row*'s members take on Plex; empty for none."""
    template = policy.member_label
    return (
        format_member_tag(template, title=row.title, group=row.group_name)
        if template
        else ""
    )


def _tag(row: MediaCollection, policy: CollectionPolicy) -> str:
    """The tag *row*'s members take in Radarr or Sonarr; empty for none."""
    template = policy.arr_tag
    return (
        format_arr_tag(template, title=row.title, group=row.group_name)
        if template
        else ""
    )


class PostSync:
    """Run every applicable step after a sync, recording the ones that fail."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        membership: Membership,
        assets: AutoAssets,
        arr: CollectionArr,
    ) -> None:
        self._access = access
        self._membership = membership
        self._assets = assets
        self._arr = arr

    async def run(self, collection_id: int) -> dict[str, str]:
        """Run what a sync does beyond membership, each step whatever the others do.

        The collection's assets are placed on the copies it has now, so each
        step delivers to every copy that lacks its content. Returns the steps
        that failed, by name, each with why.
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
            )
        failures: dict[str, str] = {}
        for name, step in self._steps(synced):
            done = await attempt(f"{name} of collection {collection_id}", step(synced))
            if isinstance(done, Failure):
                failures[name] = done.reason
        return failures

    def _steps(self, synced: SyncedCollection) -> Iterator[tuple[str, Step]]:
        """What *synced* asks for, each step named as the sync's log does."""
        policy = synced.policy
        on_plex = bool(self._plex_parts(synced.row))
        arr = self._arr.configured_for(synced.row.media_types)
        if synced.on_server:
            yield "Automatic assets", self._assets.run
        if policy.member_label and on_plex:
            yield STEP_CHOICES["member_label"], self._label_members
        if policy.arr_tag and arr:
            yield "Member tag", self._tag_members
        if policy.request_missing and arr:
            yield "Request missing", self._request_missing
        if policy.home_order is not None and on_plex:
            yield STEP_CHOICES["home_order"], self._order_home

    def _plex_parts(self, row: MediaCollection) -> list[CollectionLibrary]:
        """The libraries Plex holds it in, which keep labels and Home rows."""
        return [
            part
            for copy in row.placed
            if self._access.servers.is_plex(copy)
            for part in copy.libraries
        ]

    async def _marked(
        self,
        synced: SyncedCollection,
        mark: str,
        render: Callable[[MediaCollection, CollectionPolicy], str],
    ) -> list[CollectionItem]:
        """Every title that takes *mark*, which *render* gives a collection.

        Collections whose marks render alike share the mark, so it goes on the
        members of all of them and none takes it from another's members.
        """
        members = list(synced.members)
        async with self._access.database.read_session() as session:
            defaults = await get_app_settings(session)
            for row in await CollectionRepository(session).list_all():
                if row.rule is None or row.id == synced.collection_id:
                    continue
                # One whose template renders none marks no members.
                with suppress(InvalidFormatError):
                    theirs = render(row, resolve_policy(defaults, row.group, row.rule))
                    if theirs.casefold() == mark.casefold():
                        members += await CollectionItemRepository(session).members(
                            stored_id(row)
                        )
        return members

    async def _label_members(self, synced: SyncedCollection) -> None:
        """Label the members on Plex, so smart filters and users can find them."""
        label = _label(synced.row, synced.policy)
        members = await self._marked(synced, label, _label)
        for part in self._plex_parts(synced.row):
            labelled = {
                member.id for member in members if member.library_id == part.library_id
            }
            await self._membership.sync_labels(
                part.library_id, part.media_type, {label: labelled}
            )

    async def _tag_members(self, synced: SyncedCollection) -> None:
        """Tag the members in Radarr or Sonarr."""
        tag = _tag(synced.row, synced.policy)
        members = await self._marked(synced, tag, _tag)
        for media_type in synced.row.media_types:
            if self._arr.configured_for([media_type]):
                await self._arr.tag(
                    media_type,
                    tag,
                    [item for item in members if item.media_type is media_type],
                )

    async def _request_missing(self, synced: SyncedCollection) -> None:
        """Ask Radarr or Sonarr for the titles the collection's lists hold."""
        done = await self._arr.request_missing(
            synced.collection_id, CollectionRequest()
        )
        if done.errors:
            raise UpstreamError("; ".join(done.errors[:3]))

    async def _order_home(self, synced: SyncedCollection) -> None:
        """Order each library's promoted collections on Plex's Home by Home order."""
        async with self._access.database.read_session() as session:
            defaults = await get_app_settings(session)
            promoted = [
                (policy.home_order, row.title.casefold(), copy)
                for row in await CollectionRepository(session).list_all()
                if row.rule is not None
                for policy in [resolve_policy(defaults, row.group, row.rule)]
                if policy.home_order is not None
                and (
                    policy.visible_home
                    or policy.visible_shared
                    or policy.visible_library
                )
                for copy in row.placed
            ]
        promoted.sort(key=lambda entry: entry[:2])
        for library_id in {part.library_id for part in self._plex_parts(synced.row)}:
            await self._access.servers.smart(library_id).order_hubs(
                library_id,
                [
                    copy.held_id
                    for _, _, copy in promoted
                    if library_id in copy.library_ids
                ],
            )
