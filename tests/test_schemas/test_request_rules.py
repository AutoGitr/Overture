"""What a request must say, and may not combine."""

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.settings import AppSettingsBase
lazy from overture.domain import IncrementalThemeOrder
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.schemas.audit import AuditResult
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.collection_presets import PresetSubject
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    CollectionGeneratorBase,
    CollectionIdentity,
    SeasonalWindow,
)
lazy from overture.schemas.job_log import LogServer
lazy from overture.schemas.removal import RemovalTarget
lazy from overture.schemas.sync import SyncRunRequest, SyncScheduleConfig
lazy from overture.schemas.validators import check_group_name, collapse_name

LINK = "https://image.tmdb.org/t/p/original/a.jpg"
CUSTOM_VALUE = {
    "criteria": {
        "movie": {
            "conditions": [
                {"kind": "field", "field": "title", "operator": "is", "value": "Rocky"}
            ]
        }
    }
}


@pytest.mark.parametrize(
    ("model", "body", "message"),
    [
        (
            SaveCollectionArtRequest,
            {"url": LINK, "title_only": True},
            "Only generated art can show the title alone",
        ),
        (
            SaveCollectionArtRequest,
            {"upload_hash": "a" * 64, "poster_style": "matte"},
            "Only a poster link has a poster style",
        ),
        (
            SeasonalWindow,
            {"active_start_mmdd": "12-01"},
            "Set both active_start_mmdd and active_end_mmdd",
        ),
        (
            CollectionGeneratorBase,
            {
                "dimension": "custom",
                "custom_values": [
                    {**CUSTOM_VALUE, "name": "Rocky"},
                    {**CUSTOM_VALUE, "name": "ROCKY"},
                ],
            },
            "its own name",
        ),
        (
            BulkCollectionOperation,
            {"collection_ids": [1], "operation": "set_visibility"},
            "Choose visibility or home promotion",
        ),
        (CollectionIdentity, {"title": "  "}, "A collection needs a title"),
        (
            RemovalTarget,
            {"asset": "season_poster", "collection_ids": [1]},
            "Collections have no season posters",
        ),
    ],
)
def test_a_request_is_refused_for_what_it_combines_or_lacks(
    model: type[StrictBaseModel], body: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        model.model_validate(body)


def test_an_art_order_lists_each_entry_once() -> None:
    with pytest.raises(ValidationError, match="List each entry once"):
        AppSettingsBase.model_validate(
            {"collection_overturedb_posters": ["matte", "matte"]}
        )


@pytest.mark.parametrize("name", [".", ".."])
def test_a_group_name_is_more_than_a_relative_path(name: str) -> None:
    with pytest.raises(ValueError, match="more than dots"):
        check_group_name(name)


def test_a_name_is_more_than_whitespace() -> None:
    assert collapse_name("  Late \t night ") == "Late night"
    with pytest.raises(ValueError, match="name is required"):
        collapse_name(" \n ")


def test_a_preset_subject_owns_by_collection_or_group() -> None:
    assert PresetSubject(collection_id=7).owner == 7
    assert PresetSubject(group="Holidays").owner == "Holidays"


def test_an_audit_result_names_the_server_it_compared() -> None:
    result = AuditResult.model_validate(
        {
            "kind": "art",
            "art_type": "poster",
            "status": "local_missing",
            "title": "Alien",
        }
    )
    assert result.log_server is None
    compared = result.model_copy(update={"server_id": 1, "server": "Plex"})
    assert compared.log_server == LogServer(1, "Plex")


def test_full_sync_schedules_reject_new_media_downloads() -> None:
    with pytest.raises(ValueError, match="only to incremental"):
        SyncScheduleConfig(mode="full", download_overturedb_art=True)
    with pytest.raises(ValueError, match="only to incremental"):
        SyncScheduleConfig(
            mode="full", download_themes=IncrementalThemeOrder.THEMERRDB_OVERTUREDB
        )


def test_sync_collections_are_every_one_or_a_choice() -> None:
    with pytest.raises(ValueError, match="some collections or every collection"):
        SyncRunRequest(collection_groups=["Sagas"])
    with pytest.raises(ValueError, match="some collections or every collection"):
        SyncRunRequest(collection_ids=[7])
    with pytest.raises(ValueError, match="at least 1"):
        SyncRunRequest(include_collections=False, collection_groups=[])
    with pytest.raises(ValueError, match="at least 1"):
        SyncRunRequest(include_collections=False, collection_ids=[])
    with pytest.raises(ValueError, match="new items in libraries"):
        SyncScheduleConfig(
            mode="incremental", include_collections=False, collection_groups=["Sagas"]
        )
    with pytest.raises(ValueError, match="new items in libraries"):
        SyncScheduleConfig(
            mode="incremental", include_collections=False, collection_ids=[7]
        )
    with pytest.raises(ValueError, match="new items in libraries"):
        SyncScheduleConfig(mode="incremental", items=False)
    with pytest.raises(ValueError, match="libraries or collections"):
        SyncRunRequest(items=False, include_collections=False)
    assert not SyncRunRequest(
        items=False, include_collections=False, collection_groups=["Sagas"]
    ).items
    assert SyncRunRequest(
        items=False, include_collections=False, collection_ids=[7, 7, 9]
    ).collection_ids == [7, 9]
    assert SyncScheduleConfig(
        include_collections=False, collection_groups=["Sagas", "Sagas"]
    ).collection_groups == ["Sagas"]
