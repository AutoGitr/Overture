"""The collections feature, assembled from its focused parts."""

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.integrations.arr import ArrClient
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.adoption import CollectionAdoption
lazy from overture.services.collections.arr_requests import CollectionArr
lazy from overture.services.collections.bulk import CollectionBulk
lazy from overture.services.collections.discovery import CollectionDiscovery
lazy from overture.services.collections.display import CollectionDisplay
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.groups import CollectionGroups
lazy from overture.services.collections.library_filters import LibraryFilters
lazy from overture.services.collections.member_effects import MemberEffects
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.post_sync import (
    AutoAssets,
    HomeOrder,
    MemberLabel,
    MemberTag,
    PostSync,
    RequestMissing,
)
lazy from overture.services.collections.preset_uses import PresetUseTracker
lazy from overture.services.collections.presets import CollectionPresets
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rule_sync import RuleSync
lazy from overture.services.collections.saved_filters import SavedFilters
lazy from overture.services.collections.separators import CollectionSeparators
lazy from overture.services.collections.set_runner import CollectionSets
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.removal import AssetRemover
lazy from overture.utils.locks import KeyedLock
lazy from overture.ws.events import EventPublisher


class CollectionsService:
    """Own the collection workflows and their lifetime.

    Each attribute is one responsibility that callers use directly; this class
    only wires them together and closes what needs it.
    """

    def __init__(
        self,
        *,
        database: Database,
        provider_registry: ProviderRegistry,
        publisher: EventPublisher,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        proxy_clients: ProxyClientManager,
        app_config: Settings,
        tmdb: TMDBClient,
        mdblist: MDBListClient,
        art: CollectionArtService,
        remover: AssetRemover,
        needs: AssetNeeds,
        radarr: ArrClient | None = None,
        sonarr: ArrClient | None = None,
    ) -> None:
        self._sources = SourceResolver(
            app_config=app_config,
            tmdb=tmdb,
            mdblist=mdblist,
            radarr=radarr,
            sonarr=sonarr,
        )
        effects = MemberEffects(sources=self._sources, tmdb=tmdb)
        access = CollectionAccess(
            database=database,
            provider_registry=provider_registry,
            publisher=publisher,
            asset_locks=asset_locks,
            app_config=app_config,
            needs=needs,
        )
        validator = CollectionValidator(access=access, sources=self._sources)
        membership = Membership(access=access, sources=self._sources)
        self.reader = CollectionReader(access=access, proxy_clients=proxy_clients)
        self.discovery = CollectionDiscovery(
            access=access,
            validator=validator,
            membership=membership,
            sources=self._sources,
            app_config=app_config,
        )
        self.editor = CollectionEditor(
            access=access,
            validator=validator,
            membership=membership,
            display=CollectionDisplay(access=access),
            reader=self.reader,
            downloads=downloads,
        )
        self.adoption = CollectionAdoption(
            access=access,
            membership=membership,
            reader=self.reader,
            save_rule=self.editor.save_rule_locked,
        )
        self.themes = CollectionThemes(
            access=access, downloads=downloads, remover=remover
        )
        self.arr = CollectionArr(access=access, sources=self._sources, effects=effects)
        post_sync = PostSync(
            access=access,
            steps=(
                AutoAssets(access=access, art=art, themes=self.themes),
                MemberLabel(access=access, membership=membership),
                MemberTag(access=access, sources=self._sources, effects=effects),
                RequestMissing(access=access, sources=self._sources, arr=self.arr),
                HomeOrder(access=access),
            ),
        )
        self.rules = RuleSync(
            access=access,
            membership=membership,
            editor=self.editor,
            post_sync=post_sync,
            sources=self._sources,
        )
        self.sets = CollectionSets(
            access=access,
            validator=validator,
            membership=membership,
            editor=self.editor,
            sources=self._sources,
        )
        self.groups = CollectionGroups(
            access=access,
            validator=validator,
            editor=self.editor,
            adoption=self.adoption,
            sets=self.sets,
            rules=self.rules,
            separators=CollectionSeparators(
                access=access, editor=self.editor, rules=self.rules
            ),
        )
        self.bulk = CollectionBulk(
            access=access,
            editor=self.editor,
            adoption=self.adoption,
            art=art,
            themes=self.themes,
        )
        self.library_filters = LibraryFilters(
            access=access,
            validator=validator,
            membership=membership,
            discovery=self.discovery,
        )
        self.saved_filters = SavedFilters(access=access, validator=validator)
        self.presets = CollectionPresets(
            access=access,
            sources=self._sources,
            reader=self.reader,
            groups=self.groups,
        )
        self.preset_uses = PresetUseTracker(
            access=access, presets=self.presets, editor=self.editor, groups=self.groups
        )

    async def close(self) -> None:
        """Close the source clients."""
        await self._sources.close()
