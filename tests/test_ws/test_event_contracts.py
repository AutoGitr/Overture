"""Typed WebSocket event registry contracts."""

lazy from copy import deepcopy
lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType
lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.library import LibraryItemUpsertedEvent
lazy from overture.services.items.reads import ItemFacts, media_item_read_from_model
lazy from overture.ws.events import EVENT_REGISTRY, event_model, validate_event_payload
lazy from tests.helpers.runtime_helpers import job_payload


def _validated_payload(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Return a validated object payload for events with schema models."""
    validated = validate_event_payload(event, payload)
    assert validated is not None
    return validated


def test_event_payload_validation_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        validate_event_payload(
            "schedules.changed", {"kind": "sync", "api_key": "secret"}
        )


@pytest.mark.parametrize(
    "invalid", [{"art_type": "typo"}, {"job_type": "collection_theme"}]
)
def test_item_download_targets_reject_unknown_or_collection_asset_kinds(
    invalid: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        validate_event_payload(
            "download.started",
            {
                "job": {
                    "id": "download",
                    "kind": "download",
                    "status": "started",
                    "target": {
                        "target_type": "item",
                        "media_item_id": 1,
                        "job_type": "art",
                        **invalid,
                    },
                }
            },
        )


def test_an_event_carries_what_its_job_publishes() -> None:
    for event in ("sync.progress", "assets.art.progress"):
        fields = {"done": 1, "total": 2, "log_targets": {"Added": 1}, "read": 3}

        payload = _validated_payload(event, job_payload(event, fields))

        assert payload["job"]["status"] == "progress"
        assert {name: payload[name] for name in fields} == fields
        with pytest.raises(ValidationError):
            validate_event_payload(event, job_payload(event, {"unexpected": True}))


def test_job_envelopes_accept_typed_public_error_metadata() -> None:
    error = {"message": "failed safely"}

    payload = _validated_payload(
        "sync.failed", job_payload("sync.failed", {"job": {"error": error}})
    )

    assert payload["job"]["error"] == error


def test_every_registry_event_validates_payload_and_rejects_unknown_fields() -> None:
    for event_name, payload_model in EVENT_REGISTRY.items():
        payload = _sample_payload(event_name)
        validated = validate_event_payload(event_name, payload)

        if payload_model is None:
            # Null-payload events (e.g. ping) return None; there is no schema
            # to validate against so the unknown-field check does not apply.
            assert validated is None
            continue

        assert validated is not None

        bad_payload = dict(payload)
        bad_payload["unexpected"] = True
        with pytest.raises(ValidationError):
            validate_event_payload(event_name, bad_payload)


#: What each event that is not a job's carries.
_EXACT_SAMPLE_PAYLOADS: frozendict[str, dict[str, Any]] = frozendict(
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
        "collection.monitored": {"collection_id": 1, "monitored": True},
        "library.item.upserted": {
            "item": media_item_read_from_model(
                movie := MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie"),
                ItemFacts(assets=movie, seasons=[]),
            ).model_dump(mode="json"),
            "source": "sync",
        },
        "library.item.removed": {
            "media_item_id": 1,
            "media_type": "movie",
            "source": "library.deleted",
        },
        "library.items.changed": {"item_ids": [1, 2], "operation": "artwork"},
        "catalog.updated": {
            "enabled": True,
            "repo_url": "https://example.test/repo.git",
            "catalog_url": "https://example.test/catalog.jsonl",
        },
        "item.updated": {"media_item_id": 1},
        "job.snapshot.cleared": {
            "kind": "renamer",
            "finished_at": "2026-05-31T00:00:00+00:00",
        },
        "schedules.changed": {"kind": "sync"},
        "media-server.status": {
            "server_id": 1,
            "title": "Plex",
            "state": "unreachable",
            "message": "The media server is unavailable",
        },
    }
)

_DOWNLOAD_SAMPLE_PAYLOAD: frozendict[str, Any] = frozendict(
    {
        "job": {
            "kind": "download",
            "status": "progress",
            "id": "download-1",
            "target": {"target_type": "item", "media_item_id": 1, "job_type": "art"},
        },
    }
)


def _sample_payload(event_name: str) -> dict[str, Any]:
    """Return a valid sample payload for one registered event."""
    if event_name in _EXACT_SAMPLE_PAYLOADS:
        return deepcopy(_EXACT_SAMPLE_PAYLOADS[event_name])
    if event_name.startswith("download."):
        return dict(_DOWNLOAD_SAMPLE_PAYLOAD)
    return job_payload(event_name, {"done": 0, "total": 1})


def test_every_event_carries_every_field_of_its_payload() -> None:
    """The generated types name every field, so none is left out, null or not."""
    for event_name, payload_model in EVENT_REGISTRY.items():
        if payload_model is None:
            continue
        payload = _validated_payload(event_name, _sample_payload(event_name))
        assert set(payload) == set(payload_model.model_fields), event_name


def test_a_download_event_names_the_step_it_has_not_reached() -> None:
    payload = _validated_payload(
        "download.started",
        {
            "job": {
                "kind": "download",
                "status": "started",
                "id": "1",
                "target": {
                    "target_type": "collection",
                    "collection_id": 1,
                    "title": "Saga",
                    "job_type": "collection_art",
                    "art_type": "poster",
                },
            }
        },
    )

    assert (payload["step"], payload["steps"]) == (None, None)


def test_library_item_event_carries_every_field_including_nulls() -> None:
    read = media_item_read_from_model(
        movie := MediaItem(id=1, media_type=MediaType.MOVIE, title="Alien"),
        ItemFacts(assets=movie, seasons=[]),
    )
    payload = validate_event_payload(
        "library.item.upserted",
        LibraryItemUpsertedEvent(item=read, source="sync"),
    )

    assert payload is not None
    item = payload["item"]
    assert isinstance(item, dict)
    assert set(item) == set(type(read).model_fields)
    assert item["year"] is None
    assert read.assets.poster.url is None
    assert item["assets"] == read.assets.model_dump(mode="json")


def test_catalog_event_carries_every_field_including_nulls() -> None:

    status = CatalogStatus(
        enabled=False,
        repo_url="https://example.test/repo.git",
        catalog_url="https://example.test/catalog.jsonl",
    )
    payload = validate_event_payload("catalog.updated", status)

    assert payload is not None
    assert set(payload) == set(CatalogStatus.model_fields)
    assert payload["last_synced_at"] is None


def test_an_unregistered_event_has_no_payload() -> None:
    with pytest.raises(ValueError, match="Unregistered WebSocket event"):
        validate_event_payload("sync.vanished", {})
    with pytest.raises(ValueError, match="does not carry a JobEnvelope"):
        event_model("schedules.changed", {}, JobEnvelope)
