"""FastAPI dependency helpers."""

lazy from collections.abc import Callable
lazy from typing import Annotated

lazy from fastapi import Depends
lazy from starlette.requests import HTTPConnection

lazy from overture.runtime import RuntimeServices
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.service import ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.asset_removals import AssetRemovals
lazy from overture.services.assets import AssetsService
lazy from overture.services.audit.service import AuditService
lazy from overture.services.auth.service import AuthService
lazy from overture.services.backup.service import BackupService
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.collections.adoption import CollectionAdoption
lazy from overture.services.collections.arr_requests import CollectionArr
lazy from overture.services.collections.bulk import CollectionBulk
lazy from overture.services.collections.creator import CollectionCreator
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
lazy from overture.services.schedules.named import NamedSchedules
lazy from overture.services.servers.listing import ServerListing
lazy from overture.services.settings import SettingsService
lazy from overture.services.stats import StatsService
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.ws.connection_manager import ConnectionManager


def get_runtime(connection: HTTPConnection) -> RuntimeServices:
    """Return the runtime the app factory attached, for an HTTP route or ``/ws``."""
    runtime: RuntimeServices = connection.app.state.runtime
    return runtime


RuntimeDep = Annotated[RuntimeServices, Depends(get_runtime)]


def _service(pick: Callable[[RuntimeServices], object]) -> object:
    """Resolve what *pick* reads from the runtime."""

    def resolve(runtime: RuntimeDep) -> object:
        return pick(runtime)

    return Depends(resolve)


ArtDep = Annotated[ArtService, _service(lambda runtime: runtime.art)]
ArtSetsDep = Annotated[ArtSets, _service(lambda runtime: runtime.art_sets)]
AssetsDep = Annotated[AssetsService, _service(lambda runtime: runtime.assets)]
AuditDep = Annotated[AuditService, _service(lambda runtime: runtime.audit)]
AuthDep = Annotated[AuthService, _service(lambda runtime: runtime.auth)]
BackupsDep = Annotated[BackupService, _service(lambda runtime: runtime.backups)]
CatalogDep = Annotated[CatalogService, _service(lambda runtime: runtime.catalog)]
CollectionAdoptionDep = Annotated[
    CollectionAdoption, _service(lambda runtime: runtime.collections.adoption)
]
CollectionArrDep = Annotated[
    CollectionArr, _service(lambda runtime: runtime.collections.arr)
]
CollectionArtDep = Annotated[
    CollectionArtService, _service(lambda runtime: runtime.collection_art)
]
CollectionBulkDep = Annotated[
    CollectionBulk, _service(lambda runtime: runtime.collections.bulk)
]
CollectionCreatorDep = Annotated[
    CollectionCreator, _service(lambda runtime: runtime.collections.creator)
]
CollectionDiscoveryDep = Annotated[
    CollectionDiscovery, _service(lambda runtime: runtime.collections.discovery)
]
CollectionEditorDep = Annotated[
    CollectionEditor, _service(lambda runtime: runtime.collections.editor)
]
CollectionGroupsDep = Annotated[
    CollectionGroups, _service(lambda runtime: runtime.collections.groups)
]
CollectionPresetsDep = Annotated[
    CollectionPresets, _service(lambda runtime: runtime.collections.presets)
]
CollectionReaderDep = Annotated[
    CollectionReader, _service(lambda runtime: runtime.collections.reader)
]
CollectionSetsDep = Annotated[
    CollectionSets, _service(lambda runtime: runtime.collections.sets)
]
CollectionThemesDep = Annotated[
    CollectionThemes, _service(lambda runtime: runtime.collections.themes)
]
JobSnapshotsDep = Annotated[
    JobSnapshots, _service(lambda runtime: runtime.job_snapshots())
]
LibraryDep = Annotated[LibraryService, _service(lambda runtime: runtime.library)]
LibraryFiltersDep = Annotated[
    LibraryFilters, _service(lambda runtime: runtime.collections.library_filters)
]
NotificationsDep = Annotated[
    NotificationSettings, _service(lambda runtime: runtime.notifications)
]
PresetUsesDep = Annotated[
    PresetUseTracker, _service(lambda runtime: runtime.collections.preset_uses)
]
RealtimeSnapshotDep = Annotated[
    RealtimeSnapshotBuilder, _service(lambda runtime: runtime.realtime_snapshot())
]
RemoverDep = Annotated[AssetRemover, _service(lambda runtime: runtime.remover)]
RemovalsDep = Annotated[AssetRemovals, _service(lambda runtime: runtime.removals)]
RenamerDep = Annotated[RenamerService, _service(lambda runtime: runtime.renamer)]
SavedFiltersDep = Annotated[
    SavedFilters, _service(lambda runtime: runtime.collections.saved_filters)
]
ServerListingDep = Annotated[
    ServerListing, _service(lambda runtime: runtime.server_listing())
]
SchedulesDep = Annotated[NamedSchedules, _service(lambda runtime: runtime.schedules)]
SettingsServiceDep = Annotated[
    SettingsService, _service(lambda runtime: runtime.settings_service())
]
StatsDep = Annotated[StatsService, _service(lambda runtime: runtime.stats)]
SyncDep = Annotated[SyncEngine, _service(lambda runtime: runtime.sync)]
ThemesDep = Annotated[ThemesService, _service(lambda runtime: runtime.themes)]
TmdbItemsDep = Annotated[TmdbItemsService, _service(lambda runtime: runtime.tmdb_items)]
WebSocketsDep = Annotated[
    ConnectionManager, _service(lambda runtime: runtime.websockets)
]


def require_media_server(runtime: RuntimeDep) -> None:
    """Refuse server-bound routes while MEDIA_SERVERS=none.

    Raises:
        ConflictError: When no media server is configured.
    """
    runtime.provider_registry.require_configured()
