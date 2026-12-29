"""Typed WebSocket event registry contracts."""

lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType
lazy from overture.services.items.reads import ItemFacts, media_item_read_from_model
lazy from overture.ws.events import EVENT_REGISTRY, validate_event_payload
lazy from tests.helpers.runtime_helpers import job_payload

#: What each event carries.
_SAMPLE_PAYLOADS: frozendict[str, dict[str, Any]] = frozendict(
    {
        "ping": {},
        "realtime.snapshot": {
            "epoch": "epoch-1",
            "sequence": 3,
            "server_time": "2026-05-21T00:00:00+00:00",
            "jobs": [],
            "downloads": [],
            "catalog_status": {
                "enabled": False,
                "repo_url": "https://example.test/repo.git",
                "catalog_url": "https://example.test/catalog.jsonl",
            },
            "media_servers": [
                {"server_id": 1, "title": "Plex", "state": "reachable", "message": ""}
            ],
            "app_version": "1.0.0",
            "timezone": "Europe/Stockholm",
        },
        "collections.changed": {},
        "collection.updated": {"collection_id": 1, "titles": False},
        "library.item.upserted": {
            "item": media_item_read_from_model(
                movie := MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie"),
                ItemFacts(assets=movie, seasons=[]),
            ).model_dump(mode="json"),
        },
        "library.items.monitored": {"item_ids": [1, 2], "monitored": True},
        "library.items.removed": {"item_ids": [1, 2]},
        "catalog.updated": {
            "enabled": True,
            "repo_url": "https://example.test/repo.git",
            "catalog_url": "https://example.test/catalog.jsonl",
        },
        "job": job_payload("sync.progress", {"done": 0, "total": 1}),
        "download": {
            "id": "download-1",
            "status": "progress",
            "target": {
                "asset": "poster",
                "media_item_id": 1,
                "title": "Alien",
                "source": "TMDB",
            },
        },
        "job.snapshot.cleared": {"kind": "renamer"},
        "schedules.changed": {},
        "media-server.status": {
            "server_id": 1,
            "title": "Plex",
            "state": "unreachable",
            "message": "The media server is unavailable",
        },
    }
)


@pytest.mark.parametrize("event", EVENT_REGISTRY)
def test_every_event_carries_exactly_the_fields_of_its_payload(event: str) -> None:
    """The generated types name every field, so none is left out, null or not."""
    model, sample = EVENT_REGISTRY[event], _SAMPLE_PAYLOADS[event]
    payload = validate_event_payload(event, sample)
    if model is None:
        assert payload is None
        return
    assert payload is not None
    assert set(payload) == set(model.model_fields)
    with pytest.raises(ValidationError):
        validate_event_payload(event, sample | {"unexpected": True})


def test_an_unregistered_event_has_no_payload() -> None:
    with pytest.raises(ValueError, match="Unregistered WebSocket event"):
        validate_event_payload("sync.vanished", {})
