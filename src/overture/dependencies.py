"""FastAPI dependency helpers."""

lazy from typing import Annotated

lazy from fastapi import Depends
lazy from starlette.requests import HTTPConnection

lazy from overture.runtime import RuntimeServices
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.service import ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.assets import AssetsService
lazy from overture.services.audit.service import AuditService
lazy from overture.services.auth.service import AuthService
lazy from overture.services.backup.service import BackupService
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.collections.adoption import CollectionAdoption
lazy from overture.services.collections.arr_requests import CollectionArr
lazy from overture.services.collections.bulk import CollectionBulk
lazy from overture.services.collections.discovery import CollectionDiscovery
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.groups import CollectionGroups
lazy from overture.services.collections.library_filters import LibraryFilters
lazy from overture.services.collections.preset_uses import PresetUseTracker
lazy from overture.services.collections.presets import CollectionPresets
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.saved_filters import SavedFilters
lazy from overture.services.collections.set_runner import CollectionSets
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.services.job_snapshots import JobSnapshots
lazy from overture.services.library import LibraryService
lazy from overture.services.notifications import NotificationSettings
lazy from overture.services.realtime import RealtimeSnapshotBuilder
lazy from overture.services.removal import AssetRemover
lazy from overture.services.renamer.service import RenamerService
lazy from overture.services.servers.listing import ServerListing
lazy from overture.services.settings import SettingsService
lazy from overture.services.stats import StatsService
lazy from overture.services.storage.uploads import ArtUploads
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.ws.connection_manager import ConnectionManager


def get_runtime(connection: HTTPConnection) -> RuntimeServices:
    """Return the runtime container attached by the app factory.

    Typed as ``HTTPConnection``, the shared base of ``Request`` and
    ``WebSocket``, so one dependency resolves on both the HTTP routes and the
    ``/ws`` endpoint.
    """
    runtime = getattr(connection.app.state, "runtime", None)
    if not isinstance(runtime, RuntimeServices):
        raise RuntimeError("RuntimeServices is not attached to the FastAPI app state")
    return runtime


RuntimeDep = Annotated[RuntimeServices, Depends(get_runtime)]


def get_auth(runtime: RuntimeDep) -> AuthService:
    """Resolve this application's authentication service."""
    return runtime.auth


AuthDep = Annotated[AuthService, Depends(get_auth)]


def get_art(runtime: RuntimeDep) -> ArtService:
    """Resolve the artwork domain service."""
    return runtime.art


def get_art_uploads(runtime: RuntimeDep) -> ArtUploads:
    """Resolve the uploaded-artwork store."""
    return runtime.art.uploads


def get_collection_art(runtime: RuntimeDep) -> CollectionArtService:
    """Resolve the collection artwork service."""
    return runtime.art.collections


def get_art_sets(runtime: RuntimeDep) -> ArtSets:
    """Resolve the Mediux Sets service."""
    return runtime.art_sets


def get_library(runtime: RuntimeDep) -> LibraryService:
    """Resolve the library domain service."""
    return runtime.library


def get_sync(runtime: RuntimeDep) -> SyncEngine:
    """Resolve the sync engine service."""
    return runtime.sync


def get_audit(runtime: RuntimeDep) -> AuditService:
    """Resolve the audit domain service."""
    return runtime.audit


def get_collection_reader(runtime: RuntimeDep) -> CollectionReader:
    """Resolve the collections' reader component."""
    return runtime.collections.reader


def get_collection_discovery(runtime: RuntimeDep) -> CollectionDiscovery:
    """Resolve the collections' discovery component."""
    return runtime.collections.discovery


def get_collection_editor(runtime: RuntimeDep) -> CollectionEditor:
    """Resolve the collections' editor component."""
    return runtime.collections.editor


def get_collection_adoption(runtime: RuntimeDep) -> CollectionAdoption:
    """Resolve the collections' adoption component."""
    return runtime.collections.adoption


def get_collection_groups(runtime: RuntimeDep) -> CollectionGroups:
    """Resolve the collections' groups component."""
    return runtime.collections.groups


def get_collection_sets(runtime: RuntimeDep) -> CollectionSets:
    """Resolve the collections' sets component."""
    return runtime.collections.sets


def get_collection_bulk(runtime: RuntimeDep) -> CollectionBulk:
    """Resolve the collections' bulk component."""
    return runtime.collections.bulk


def get_collection_presets(runtime: RuntimeDep) -> CollectionPresets:
    """Resolve the collections' presets component."""
    return runtime.collections.presets


def get_preset_uses(runtime: RuntimeDep) -> PresetUseTracker:
    """Resolve the collections' preset uses component."""
    return runtime.collections.preset_uses


def get_collection_themes(runtime: RuntimeDep) -> CollectionThemes:
    """Resolve the collections' themes component."""
    return runtime.collections.themes


def get_library_filters(runtime: RuntimeDep) -> LibraryFilters:
    """Resolve the custom library filters component."""
    return runtime.collections.library_filters


def get_saved_filters(runtime: RuntimeDep) -> SavedFilters:
    """Resolve the saved library filters component."""
    return runtime.collections.saved_filters


def get_collection_arr(runtime: RuntimeDep) -> CollectionArr:
    """Resolve the collections' arr component."""
    return runtime.collections.arr


def get_remover(runtime: RuntimeDep) -> AssetRemover:
    """Resolve what deletes managed asset files and server copies."""
    return runtime.remover


def get_themes(runtime: RuntimeDep) -> ThemesService:
    """Resolve the themes domain service."""
    return runtime.themes


def get_tmdb_items(runtime: RuntimeDep) -> TmdbItemsService:
    """Resolve the TMDB search and unsaved-item service."""
    return runtime.tmdb_items


def get_backups(runtime: RuntimeDep) -> BackupService:
    """Resolve the backup service."""
    return runtime.backups


def get_catalog(runtime: RuntimeDep) -> CatalogService:
    """Resolve the catalog domain service."""
    return runtime.catalog


def get_assets(runtime: RuntimeDep) -> AssetsService:
    """Resolve the Assets schedule domain service."""
    return runtime.assets


def get_renamer(runtime: RuntimeDep) -> RenamerService:
    """Resolve the Renamer service."""
    return runtime.renamer


def get_notifications(runtime: RuntimeDep) -> NotificationSettings:
    """Resolve the notification rules and test sending."""
    return runtime.notifications


def get_stats(runtime: RuntimeDep) -> StatsService:
    """Resolve the application statistics service."""
    return runtime.stats


def get_websockets(runtime: RuntimeDep) -> ConnectionManager:
    """Resolve the WebSocket connection manager."""
    return runtime.websockets


def get_server_listing(runtime: RuntimeDep) -> ServerListing:
    """Resolve what the media servers offer: their libraries and web links."""
    return runtime.server_listing()


def get_settings_service(runtime: RuntimeDep) -> SettingsService:
    """Resolve the application settings service."""
    return runtime.settings_service()


def get_job_snapshots(runtime: RuntimeDep) -> JobSnapshots:
    """Resolve what clients read and clear of the job slots' runs."""
    return runtime.job_snapshots()


def get_realtime_snapshot(runtime: RuntimeDep) -> RealtimeSnapshotBuilder:
    """Resolve a builder of one realtime snapshot."""
    return runtime.realtime_snapshot()


ArtDep = Annotated[ArtService, Depends(get_art)]
ArtSetsDep = Annotated[ArtSets, Depends(get_art_sets)]
RemoverDep = Annotated[AssetRemover, Depends(get_remover)]
ArtUploadsDep = Annotated[ArtUploads, Depends(get_art_uploads)]
CollectionArtDep = Annotated[CollectionArtService, Depends(get_collection_art)]
LibraryDep = Annotated[LibraryService, Depends(get_library)]
SyncDep = Annotated[SyncEngine, Depends(get_sync)]
AuditDep = Annotated[AuditService, Depends(get_audit)]
CollectionReaderDep = Annotated[CollectionReader, Depends(get_collection_reader)]
CollectionDiscoveryDep = Annotated[
    CollectionDiscovery, Depends(get_collection_discovery)
]
CollectionEditorDep = Annotated[CollectionEditor, Depends(get_collection_editor)]
CollectionAdoptionDep = Annotated[CollectionAdoption, Depends(get_collection_adoption)]
CollectionGroupsDep = Annotated[CollectionGroups, Depends(get_collection_groups)]
CollectionSetsDep = Annotated[CollectionSets, Depends(get_collection_sets)]
CollectionBulkDep = Annotated[CollectionBulk, Depends(get_collection_bulk)]
CollectionPresetsDep = Annotated[CollectionPresets, Depends(get_collection_presets)]
PresetUsesDep = Annotated[PresetUseTracker, Depends(get_preset_uses)]
CollectionThemesDep = Annotated[CollectionThemes, Depends(get_collection_themes)]
CollectionArrDep = Annotated[CollectionArr, Depends(get_collection_arr)]
LibraryFiltersDep = Annotated[LibraryFilters, Depends(get_library_filters)]
SavedFiltersDep = Annotated[SavedFilters, Depends(get_saved_filters)]
ThemesDep = Annotated[ThemesService, Depends(get_themes)]
TmdbItemsDep = Annotated[TmdbItemsService, Depends(get_tmdb_items)]
BackupsDep = Annotated[BackupService, Depends(get_backups)]
CatalogDep = Annotated[CatalogService, Depends(get_catalog)]
AssetsDep = Annotated[AssetsService, Depends(get_assets)]
RenamerDep = Annotated[RenamerService, Depends(get_renamer)]
StatsDep = Annotated[StatsService, Depends(get_stats)]
NotificationsDep = Annotated[NotificationSettings, Depends(get_notifications)]
WebSocketsDep = Annotated[ConnectionManager, Depends(get_websockets)]
ServerListingDep = Annotated[ServerListing, Depends(get_server_listing)]
SettingsServiceDep = Annotated[SettingsService, Depends(get_settings_service)]
JobSnapshotsDep = Annotated[JobSnapshots, Depends(get_job_snapshots)]
RealtimeSnapshotDep = Annotated[RealtimeSnapshotBuilder, Depends(get_realtime_snapshot)]


def require_media_server(runtime: RuntimeDep) -> None:
    """Refuse server-bound routes while MEDIA_SERVERS=none.

    Raises:
        ConflictError: When no media server is configured.
    """
    runtime.provider_registry.require_configured()
