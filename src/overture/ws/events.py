"""WebSocket events: their registry, payload checks and the port publishing them."""

lazy from typing import Protocol

lazy from pydantic import BaseModel

lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.collections import CollectionUpdatedEvent
lazy from overture.schemas.downloads import DownloadEvent
lazy from overture.schemas.job_snapshots import JobSnapshotClearedEvent
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.library import (
    ItemIds,
    ItemsMonitored,
    LibraryItemUpsertedEvent,
)
lazy from overture.schemas.media_server import MediaServerStatus
lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.utils.types import JsonValue


class EventPublisher(Protocol):
    """Publishes events to connected clients."""

    def publish(self, event: str, payload: object = None) -> None:
        """Send *event* with *payload*, checked against its registered schema."""
        ...


#: Every event a client receives, with the schema of what it carries, if anything.
EVENT_REGISTRY: frozendict[str, type[BaseModel] | None] = frozendict(
    {
        "ping": None,
        "realtime.snapshot": RealtimeSnapshot,
        "job": JobEvent,
        "download": DownloadEvent,
        "collections.changed": None,
        "collection.updated": CollectionUpdatedEvent,
        "library.item.upserted": LibraryItemUpsertedEvent,
        "library.items.monitored": ItemsMonitored,
        "library.items.removed": ItemIds,
        "catalog.updated": CatalogStatus,
        "job.snapshot.cleared": JobSnapshotClearedEvent,
        "schedules.changed": None,
        "media-server.status": MediaServerStatus,
    }
)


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
