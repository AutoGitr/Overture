"""WebSocket events: their registry, payload checks and the port publishing them."""

lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from typing import Protocol

lazy from pydantic import BaseModel

lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.schemas.asset_runs import AssetsArtJobEvent, AssetsThemesJobEvent
lazy from overture.schemas.audit import AuditFixEvent, AuditProgressEvent
lazy from overture.schemas.backup import BackupJobEvent
lazy from overture.schemas.catalog import CatalogStatus, CatalogSyncEvent
lazy from overture.schemas.collections import (
    CollectionMonitoredEvent,
    CollectionUpdatedEvent,
)
lazy from overture.schemas.common import JsonValue
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.schemas.job_snapshots import JobSnapshotClearedEvent
lazy from overture.schemas.library import (
    BulkItemOperationResult,
    ItemUpdatedEvent,
    LibraryItemRemovedEvent,
    LibraryItemUpsertedEvent,
)
lazy from overture.schemas.media_server import MediaServerStatus
lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.schemas.renamer import RenamerProgressEvent
lazy from overture.schemas.schedules import SchedulesChangedEvent
lazy from overture.schemas.sync import SyncJobEvent


class EventPublisher(Protocol):
    """Publishes validated events to connected clients."""

    async def broadcast(
        self,
        event: str,
        payload: object = None,
        *,
        before_publish: Callable[[str, object], None] | None = None,
    ) -> None:
        """Publish *event* with *payload*, calling *before_publish* just before."""
        ...

    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, object] | None],
    ) -> bool:
        """Publish the event *builder* returns, if any, and return whether it did."""
        ...


@dataclass(slots=True, frozen=True)
class WebSocketEventDefinition:
    """Registered WebSocket event metadata."""

    name: str
    payload_model: type[BaseModel] | None
    snapshot: bool = False


def _lifecycle_events(
    kind: JobKind, payload_model: type[BaseModel]
) -> dict[str, WebSocketEventDefinition]:
    """Build the lifecycle event definitions for one managed job kind.

    The runner decides between the statuses, and the slot itself publishes
    ``stopped`` or ``failed`` for a run that was cancelled or crashed, so
    every job registers all of them rather than the subset its happy path
    happens to use.
    """
    return {
        f"{kind.event_prefix}.{status}": WebSocketEventDefinition(
            f"{kind.event_prefix}.{status}",
            payload_model,
            snapshot=status.terminal,
        )
        for status in LifecycleStatus
    }


EVENT_REGISTRY: frozendict[str, WebSocketEventDefinition] = frozendict(
    {
        "ping": WebSocketEventDefinition("ping", None),
        "realtime.snapshot": WebSocketEventDefinition(
            "realtime.snapshot", RealtimeSnapshot
        ),
        **_lifecycle_events(JobKind.SYNC, SyncJobEvent),
        **_lifecycle_events(JobKind.ASSETS_ART, AssetsArtJobEvent),
        **_lifecycle_events(JobKind.ASSETS_THEMES, AssetsThemesJobEvent),
        **_lifecycle_events(JobKind.RENAMER, RenamerProgressEvent),
        **_lifecycle_events(JobKind.AUDIT, AuditProgressEvent),
        **_lifecycle_events(JobKind.AUDIT_FIX, AuditFixEvent),
        "download.started": WebSocketEventDefinition(
            "download.started", DownloadJobEvent
        ),
        "download.progress": WebSocketEventDefinition(
            "download.progress", DownloadJobEvent
        ),
        "download.completed": WebSocketEventDefinition(
            "download.completed", DownloadJobEvent
        ),
        "download.failed": WebSocketEventDefinition(
            "download.failed", DownloadJobEvent
        ),
        "download.cancelled": WebSocketEventDefinition(
            "download.cancelled", DownloadJobEvent
        ),
        "collections.changed": WebSocketEventDefinition("collections.changed", None),
        "collection.updated": WebSocketEventDefinition(
            "collection.updated", CollectionUpdatedEvent
        ),
        "collection.monitored": WebSocketEventDefinition(
            "collection.monitored", CollectionMonitoredEvent
        ),
        **_lifecycle_events(JobKind.CATALOG_SYNC, CatalogSyncEvent),
        **_lifecycle_events(JobKind.BACKUP, BackupJobEvent),
        "library.item.upserted": WebSocketEventDefinition(
            "library.item.upserted", LibraryItemUpsertedEvent
        ),
        "library.item.removed": WebSocketEventDefinition(
            "library.item.removed", LibraryItemRemovedEvent
        ),
        "library.items.changed": WebSocketEventDefinition(
            "library.items.changed", BulkItemOperationResult
        ),
        "catalog.updated": WebSocketEventDefinition("catalog.updated", CatalogStatus),
        "item.updated": WebSocketEventDefinition("item.updated", ItemUpdatedEvent),
        "job.snapshot.cleared": WebSocketEventDefinition(
            "job.snapshot.cleared", JobSnapshotClearedEvent
        ),
        "schedules.changed": WebSocketEventDefinition(
            "schedules.changed", SchedulesChangedEvent
        ),
        "media-server.status": WebSocketEventDefinition(
            "media-server.status", MediaServerStatus
        ),
    }
)


def event_model[ModelT: BaseModel](
    event: str, payload: object, expected: type[ModelT]
) -> ModelT:
    """Return *payload* as the registered schema of *event*, which is an *expected*.

    Raises:
        ValueError: When the event is unregistered or its schema is not an
            *expected*.
    """
    definition = EVENT_REGISTRY.get(event)
    model = None if definition is None else definition.payload_model
    if model is None or not issubclass(model, expected):
        raise ValueError(f"{event} does not carry a {expected.__name__}")
    return model.model_validate(payload)


def validate_event_payload(event: str, payload: object) -> dict[str, JsonValue] | None:
    """Validate a WebSocket payload against the registered schema."""
    definition = EVENT_REGISTRY.get(event)
    if definition is None:
        raise ValueError(f"Unregistered WebSocket event: {event}")
    if definition.payload_model is None:
        return None
    if isinstance(payload, definition.payload_model):
        model = payload
    else:
        model = definition.payload_model.model_validate(payload)
    # Every field is sent, null or not: the generated types name them all.
    fields: dict[str, JsonValue] = model.model_dump(mode="json")
    return fields
