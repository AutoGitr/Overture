"""WebSocket events: their registry, payload checks and the port publishing them."""

lazy from collections.abc import Callable
lazy from typing import Protocol

lazy from pydantic import BaseModel

lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.schemas.asset_runs import AssetsJobEvent
lazy from overture.schemas.audit import AuditProgressEvent
lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.collections import (
    CollectionMonitoredEvent,
    CollectionUpdatedEvent,
)
lazy from overture.schemas.common import JobEnvelope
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
lazy from overture.utils.types import JsonValue


class EventPublisher(Protocol):
    """Publishes validated events to connected clients."""

    async def broadcast(
        self,
        event: str,
        payload: object = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Publish *event* with *payload*, calling *before_publish* just before."""
        ...

    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, object] | None],
    ) -> None:
        """Publish the event *builder* returns, if any."""
        ...


def _job_events(
    kind: JobKind, payload_model: type[JobEnvelope] = JobEnvelope
) -> dict[str, type[BaseModel]]:
    """Register every lifecycle event of one job kind.

    The runner decides between the statuses, and the slot itself publishes
    ``stopped`` or ``failed`` for a run that was cancelled or crashed, so
    every job registers all of them rather than the subset its happy path
    happens to use.
    """
    return {
        f"{kind.event_prefix}.{status}": payload_model for status in LifecycleStatus
    }


#: Every event a client receives, with the schema of what it carries, if anything.
EVENT_REGISTRY: frozendict[str, type[BaseModel] | None] = frozendict(
    {
        "ping": None,
        "realtime.snapshot": RealtimeSnapshot,
        **_job_events(JobKind.SYNC),
        **_job_events(JobKind.ASSETS_ART, AssetsJobEvent),
        **_job_events(JobKind.ASSETS_THEMES, AssetsJobEvent),
        **_job_events(JobKind.RENAMER, RenamerProgressEvent),
        **_job_events(JobKind.AUDIT, AuditProgressEvent),
        **_job_events(JobKind.AUDIT_FIX),
        **_job_events(JobKind.CATALOG_SYNC),
        **_job_events(JobKind.BACKUP),
        "download.started": DownloadJobEvent,
        "download.progress": DownloadJobEvent,
        "download.completed": DownloadJobEvent,
        "download.failed": DownloadJobEvent,
        "download.cancelled": DownloadJobEvent,
        "collections.changed": None,
        "collection.updated": CollectionUpdatedEvent,
        "collection.monitored": CollectionMonitoredEvent,
        "library.item.upserted": LibraryItemUpsertedEvent,
        "library.item.removed": LibraryItemRemovedEvent,
        "library.items.changed": BulkItemOperationResult,
        "catalog.updated": CatalogStatus,
        "item.updated": ItemUpdatedEvent,
        "job.snapshot.cleared": JobSnapshotClearedEvent,
        "schedules.changed": SchedulesChangedEvent,
        "media-server.status": MediaServerStatus,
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
    model = EVENT_REGISTRY.get(event)
    if model is None or not issubclass(model, expected):
        raise ValueError(f"{event} does not carry a {expected.__name__}")
    return model.model_validate(payload)


def validate_event_payload(event: str, payload: object) -> dict[str, JsonValue] | None:
    """Return *payload* as JSON, checked against the registered schema of *event*."""
    if event not in EVENT_REGISTRY:
        raise ValueError(f"Unregistered WebSocket event: {event}")
    schema = EVENT_REGISTRY[event]
    if schema is None:
        return None
    # Every field is sent, null or not: the generated types name them all.
    fields: dict[str, JsonValue] = schema.model_validate(payload).model_dump(
        mode="json"
    )
    return fields
