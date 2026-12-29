"""Portable collection files: the gallery, files read from disk, and exports.

Each collection and set of a file is listed as what creates it here; these
tests save every OvertureDB preset the way the form sends it.
"""

lazy import json
lazy import os
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import AsyncMock, patch
lazy from urllib.parse import parse_qs, urlsplit

lazy import pytest
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.preset_use import PresetUse
lazy from overture.domain import (
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    PresetCategory,
    ServerAsset,
    SetDimension,
)
lazy from overture.schemas.collection_additions import AddedCollection
lazy from overture.schemas.collection_presets import (
    CollectionPresetFile,
    PortableCollection,
    PortableGroup,
    PortableSet,
    PresetArt,
    PresetExportRequest,
    PresetImage,
    PresetMetadata,
    PresetPoster,
    PresetSubject,
    PresetUseReview,
)
lazy from overture.schemas.collections import (
    CollectionDetail,
    CollectionGenerator,
    CollectionLibraryCriteria,
    CollectionRuleWrite,
)
lazy from overture.schemas.criteria import FilterGroup, MdblistSource
lazy from overture.services.catalog import issue as catalog_issue
lazy from overture.utils.errors import InvalidRequestError, NotFoundError, UpstreamError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import Manager, beside, where
lazy from tests.helpers.collection_helpers import (
    library_rule,
    sources,
    stored_collection,
)
lazy from tests.helpers.collection_workflows import (
    add,
    add_set,
    choose,
    save,
    save_group,
)
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.sync_helpers import RecordedReport

ROOT = Path(__file__).resolve().parents[3]
OVERTUREDB = Path(os.environ.get("OVERTUREDB_DIR", ROOT.parent / "OvertureDB"))
POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"
BACKGROUND = "https://image.tmdb.org/t/p/original/background.jpg"
ACTION = where(FilterField.GENRE, FilterOperator.IS, "Action")


def holidays(**changes: Any) -> CollectionPresetFile:
    """A file adding a seasonal collection and a set of decades."""
    fields: dict[str, Any] = {
        "preset": PresetMetadata(
            id="holidays",
            title="Holidays",
            description="Holiday titles.",
            category=PresetCategory.SEASONAL,
            media_types=[MediaType.MOVIE],
        ),
        "groups": [
            PortableGroup(
                name="Decades",
                minimum_items=1,
                generator=PortableSet(
                    dimension=SetDimension.DECADE,
                    media_types=[MediaType.MOVIE],
                    title_format="{value}s",
                    smart=True,
                ),
            )
        ],
        "collections": [
            PortableCollection(
                title="Action Night",
                collection_group="Holidays",
                active_start_mmdd="12-01",
                active_end_mmdd="12-26",
                smart=True,
                criteria={MediaType.MOVIE: ACTION},
                art=PresetArt(
                    poster=PresetPoster(url=POSTER),
                    background=PresetImage(url=BACKGROUND),
                ),
            )
        ],
    }
    return CollectionPresetFile(**fields | changes)


async def test_an_export_is_a_file_another_install_can_add(
    manager: Manager,
) -> None:
    service = manager.service
    await add_set(
        manager,
        "Decades",
        minimum_items=2,
        generator=CollectionGenerator(
            dimension=SetDimension.DECADE, library_ids=["1:movies"]
        ),
    )
    await service.groups.sync("Decades", RecordedReport())
    action = await save(
        manager,
        library_rule(criteria=ACTION, minimum_items=1, request_missing=True),
        title="Action",
        group="Decades",
    )
    local = await save(
        manager,
        library_rule(
            criteria=where(FilterField.FOLDER, FilterOperator.CONTAINS, "/media")
        ),
        title="Local",
    )
    labelled = await save(
        manager,
        library_rule(criteria=where(FilterField.LABEL, FilterOperator.IS, "x")),
        title="Labelled",
    )
    generated = [
        row for row in await service.reader.listed() if row.generated_value is not None
    ]
    assert generated

    exported = await service.presets.export(
        PresetExportRequest(
            groups=["decades", "Missing"],
            collection_ids=[local.id, labelled.id, generated[0].id],
        )
    )
    assert exported.text is not None
    assert exported.count == 3
    file = CollectionPresetFile.model_validate_json(exported.text)
    assert [group.name for group in file.groups] == ["Decades"]
    assert file.groups[0].generator == PortableSet(
        dimension=SetDimension.DECADE, media_types=[MediaType.MOVIE]
    )
    assert file.groups[0].minimum_items == 2
    assert [collection.title for collection in file.collections] == [
        "Action",
        "Labelled",
    ]
    [first, _] = file.collections
    assert first.criteria == {MediaType.MOVIE: ACTION}
    assert first.minimum_items == 1
    assert {(refusal.title, refusal.reason) for refusal in exported.refused} == {
        ("Missing", "No such group"),
        ("Local", "It tests folder, which only this install has"),
        (generated[0].title, "Its group's set makes it; export the group"),
    }
    assert exported.warnings == ["Labelled: tests labels another install may lack"]
    assert action.title not in {refusal.title for refusal in exported.refused}
    # It holds what each collection is, as it was chosen: nothing it inherits,
    # shows as its templates render it, or leaves to the install's defaults.
    action_text = json.loads(exported.text)["collections"][0]
    assert action_text == {
        "title": "Action",
        "collection_group": "Decades",
        "minimum_items": 1,
        "smart": False,
        "criteria": {"movie": ACTION.model_dump(mode="json")},
    }


async def test_the_preset_issue_fills_the_title_and_file_and_names_its_source(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = manager.service
    [item] = (await service.presets.read_file(holidays(groups=[]))).items
    assert item.addition is not None
    typed = await add(manager, item.addition)

    issue = await service.preset_uses.issue(
        PresetSubject(collection_id=typed.collection_id)
    )
    assert issue.url is not None
    query = parse_qs(urlsplit(issue.url).query)
    assert query["template"] == ["preset.yml"]
    assert query["preset_title"] == ["Action Night"]
    file = json.loads(query["preset_file"][0])
    assert [entry["title"] for entry in file["collections"]] == ["Action Night"]
    assert issue.notes == ["Describe the preset and choose its category"]

    await service.editor.delete(typed.collection_id or 0)
    collection = await add_collection(manager)
    # A file too long for a link is attached by hand instead.
    monkeypatch.setattr(catalog_issue, "MAX_ISSUE_URL_LENGTH", 200)
    issue = await service.preset_uses.issue(PresetSubject(collection_id=collection.id))
    assert issue.url is not None
    assert "preset_file" not in parse_qs(urlsplit(issue.url).query)
    assert issue.notes[0] == "Attach the exported file under Preset file"
    assert "give holidays as the Preset ID" in issue.notes[-1]


async def test_an_export_of_nothing_portable_has_no_file(
    manager: Manager,
) -> None:
    exported = await manager.service.presets.export(
        PresetExportRequest(groups=["Nothing here"])
    )
    assert (exported.text, exported.count) == (None, 0)
    assert [refusal.reason for refusal in exported.refused] == ["No such group"]


def _published(**changes: Any) -> dict[str, Any]:
    return holidays(**changes).model_dump(mode="json")


async def test_the_gallery_lists_presets_by_category_with_what_keeps_them_from_use(
    manager: Manager,
) -> None:
    newer = _published() | {"preset": {"id": "newer"}, "future": True}
    charts = _published(
        preset=PresetMetadata(
            id="charts",
            title="Charts",
            description="Popular titles.",
            category=PresetCategory.CHARTS,
            media_types=[MediaType.MOVIE],
        ),
        groups=[],
        collections=[
            PortableCollection(
                title="Trending",
                smart=True,
                criteria={MediaType.MOVIE: ACTION},
            )
        ],
    )
    bundle = (
        {"generated_at": "2026-11-01T00:00:00Z", "source_revision": "a" * 40},
        [newer, _published(), "not a preset", charts],
    )
    with patch(
        "overture.services.collections.presets.fetch_presets",
        AsyncMock(return_value=bundle),
    ):
        gallery = await manager.service.presets.gallery()
    assert gallery.error is None
    assert gallery.generated_at == datetime(2026, 11, 1, tzinfo=UTC)
    # Charts come before Seasonal; what cannot be read is left out.
    first, second = gallery.presets
    assert [listing.id for listing in (first, second)] == ["charts", "holidays"]
    assert second.preset == holidays().preset
    assert [(item.kind, item.name) for item in second.items] == [
        ("set", "Decades"),
        ("collection", "Action Night"),
    ]
    assert second.setup == []

    with patch(
        "overture.services.collections.presets.fetch_presets",
        AsyncMock(
            side_effect=UpstreamError("OvertureDB's presets could not be downloaded")
        ),
    ):
        failed = await manager.service.presets.gallery()
    assert failed.error == "OvertureDB's presets could not be downloaded"
    assert failed.presets == []


async def test_a_use_says_that_overturedbs_presets_cannot_be_read(
    manager: Manager,
) -> None:
    collection = await add_collection(manager)
    with patch(
        "overture.services.collections.presets.fetch_presets",
        AsyncMock(side_effect=UpstreamError("OvertureDB could not be reached")),
    ):
        uses = await manager.service.preset_uses.read_all()
    assert uses.error == "OvertureDB could not be reached"
    # That nothing could be compared is not that the preset is gone.
    assert [(use.collection_id, use.changes, use.gone) for use in uses.uses] == [
        (collection.id, [], False)
    ]


def test_a_file_tests_only_what_another_install_has() -> None:
    with pytest.raises(ValueError, match="Folder names something only one install"):
        holidays(
            collections=[
                PortableCollection(
                    title="Local",
                    criteria={
                        MediaType.MOVIE: where(
                            FilterField.FOLDER, FilterOperator.IS, "/media"
                        )
                    },
                )
            ]
        )
    with pytest.raises(ValueError, match="holds shows it does not list"):
        holidays(
            collections=[
                PortableCollection(title="Shows", criteria={MediaType.SHOW: ACTION})
            ]
        )
    with pytest.raises(ValueError, match="Add a condition for each media type"):
        PortableCollection(title="Empty", criteria={MediaType.MOVIE: FilterGroup()})
    with pytest.raises(ValueError, match="Give each collection its own title"):
        holidays(collections=holidays().collections * 2)
    with pytest.raises(ValueError, match="Add a collection or a set"):
        CollectionPresetFile()


async def filled(manager: Manager, file: CollectionPresetFile) -> list[Any]:
    """What adds each item of *file* on the manager's servers."""
    listing = await manager.service.presets.read_file(file)
    return [item.addition for item in listing.items]


async def test_an_item_is_filled_in_for_every_library_of_what_it_holds(
    manager: Manager,
) -> None:
    file = holidays(
        collections=[
            *holidays().collections,
            PortableCollection(
                title="Ungrouped", limit=5, criteria={MediaType.SHOW: ACTION}
            ),
        ],
        groups=[*holidays().groups, PortableGroup(name="HOLIDAYS", minimum_items=3)],
        preset=None,
    )

    decades, night, ungrouped = await filled(manager, file)

    assert (decades.group, decades.policy.minimum_items) == ("Decades", 1)
    assert decades.policy.generator.library_ids == ["1:extra", "1:movies"]
    assert decades.policy.generator.smart
    assert decades.source == file.groups[0]
    assert [library.library_id for library in night.rule.libraries] == [
        "1:extra",
        "1:movies",
    ]
    assert (night.rule.smart, night.rule.active_start_mmdd) == (True, "12-01")
    assert (night.source, night.source_group) == (file.collections[0], file.groups[1])
    assert [library.library_id for library in ungrouped.rule.libraries] == ["1:shows"]
    assert (ungrouped.rule.limit, ungrouped.source_group) == (5, None)


async def test_a_collection_in_its_presets_set_leaves_the_sets_defaults(
    manager: Manager,
) -> None:
    [night] = holidays().collections
    file = holidays(
        collections=[night.model_copy(update={"collection_group": "Decades"})]
    )

    _, beside_the_set = await filled(manager, file)

    assert beside_the_set.source_group is None


async def test_an_item_is_only_as_smart_and_ordered_as_a_server_keeps_it(
    manager: Manager, keyed_config: Settings
) -> None:
    jellyfin = beside(manager, keyed_config)
    [group] = holidays().groups
    [night] = holidays().collections
    order = {"order_type": CollectionOrder.ADDED_DESC}
    file = holidays(
        groups=[group.model_copy(update=order)],
        collections=[night.model_copy(update=order)],
    )

    for service, smart, kept in (
        (manager, True, CollectionOrder.ADDED_DESC),
        (jellyfin, False, None),
    ):
        decades, collection = await filled(service, file)
        assert (decades.policy.generator.smart, decades.policy.order_type) == (
            smart,
            kept,
        )
        assert (collection.rule.smart, collection.rule.order_type) == (smart, kept)


async def test_a_smart_item_gets_no_order_of_its_own(manager: Manager) -> None:
    [night] = holidays().collections
    [group] = holidays().groups
    custom = {"order_type": CollectionOrder.CUSTOM}
    file = holidays(
        groups=[group.model_copy(update=custom)],
        collections=[
            night.model_copy(update=custom),
            night.model_copy(update=custom | {"smart": False, "title": "Regular"}),
        ],
    )

    decades, smart, regular = await filled(manager, file)

    assert decades.policy.order_type is None
    assert smart.rule.order_type is None
    assert regular.rule.order_type is CollectionOrder.CUSTOM


async def test_an_item_no_library_can_hold_is_listed_without_what_adds_it(
    manager: Manager,
) -> None:
    async with manager.database.write_session() as session:
        for library in (await session.exec(select(Library))).all():
            if library.media_type is MediaType.MOVIE:
                library.removed_at = utc_now()
                session.add(library)

    assert await filled(manager, holidays()) == [None, None]


async def test_a_preset_says_what_to_set_up_for_its_lists(
    manager: Manager, app_config: Settings
) -> None:
    [collection] = holidays().collections
    listed = sources(MdblistSource(identifiers=["owner/list"]))
    file = holidays(
        collections=[
            collection.model_copy(update={"criteria": {MediaType.MOVIE: listed}})
        ]
    )

    ready = await manager.service.presets.read_file(file)
    unkeyed = beside(manager, app_config).service.presets

    assert ready.setup == []
    assert "MDBLIST_API_KEY" in " ".join((await unkeyed.read_file(file)).setup)
    with _gallery(file):
        [published] = (await unkeyed.gallery()).presets
    assert "MDBLIST_API_KEY" in " ".join(published.setup)


async def test_a_published_file_that_does_not_describe_itself_is_no_preset(
    manager: Manager,
) -> None:
    with _gallery(holidays(preset=None)):
        gallery = await manager.service.presets.gallery()

    assert gallery.presets == []


async def test_a_file_read_from_disk_is_listed_as_a_preset_is(
    manager: Manager,
) -> None:
    listing = await manager.service.presets.read_file(holidays(preset=None))
    assert (listing.id, listing.preset, listing.setup) == ("file", None, [])
    described = await manager.service.presets.read_file(holidays())
    assert (described.id, described.preset) == ("file", holidays().preset)
    assert [(item.kind, item.name) for item in listing.items] == [
        ("set", "Decades"),
        ("collection", "Action Night"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(path.read_text(), id=path.stem)
        for path in sorted((OVERTUREDB / "data/presets").glob("*.json"))
    ]
    or [pytest.param("", marks=pytest.mark.skip(reason="No OvertureDB checkout"))],
)
async def test_every_overturedb_preset_saves_on_plex(
    manager: Manager, text: str
) -> None:
    """Each item of a published preset is created as listed."""
    file = CollectionPresetFile.model_validate_json(text)
    for collection in file.collections:
        # A preset may leave the group to the person adding it, who picks one.
        collection.collection_group = collection.collection_group or "Picked"

    added = await add_items(manager, file)

    assert len(added) == len(file.collections) + sum(
        group.generator is not None for group in file.groups
    )


def _bundle(*files: CollectionPresetFile) -> tuple[dict[str, Any], list[object]]:
    """OvertureDB's presets bundle, holding *files*."""
    return (
        {"generated_at": "2026-11-01T00:00:00Z", "source_revision": "a" * 40},
        [file.model_dump(mode="json") for file in files],
    )


def _gallery(*files: CollectionPresetFile) -> Any:
    return patch(
        "overture.services.collections.presets.fetch_presets",
        AsyncMock(return_value=_bundle(*files)),
    )


async def add_items(
    manager: Manager, file: CollectionPresetFile
) -> list[AddedCollection]:
    """Create everything the gallery lists while OvertureDB publishes *file*."""
    with _gallery(file):
        gallery = await manager.service.presets.gallery()
    return [
        await add(manager, item.addition)
        for listing in gallery.presets
        for item in listing.items
        if item.addition is not None
    ]


async def add_collection(
    manager: Manager, file: CollectionPresetFile | None = None
) -> CollectionDetail:
    """Create the one collection of a preset, Holidays' without a *file*."""
    [added] = await add_items(manager, file or holidays(groups=[]))
    return await manager.service.reader.get(added.collection_id or 0)


COMEDY = where(FilterField.GENRE, FilterOperator.IS, "Comedy")


async def test_a_collection_from_a_preset_takes_only_what_overturedb_changed(
    manager: Manager,
) -> None:
    service = manager.service
    collection = await add_collection(manager)
    with _gallery(holidays()):
        [use] = (await service.preset_uses.read_all()).uses
    assert (use.collection_id, use.item, use.preset_title, use.changes) == (
        collection.id,
        "Action Night",
        "Holidays",
        [],
    )
    # The person picks a sort title of their own, which OvertureDB never sets.
    await choose(manager, collection.id, sort_title_format="~{title}")

    [changed] = holidays(groups=[]).collections
    newer = holidays(
        groups=[],
        collections=[
            changed.model_copy(
                update={
                    "criteria": {MediaType.MOVIE: COMEDY},
                    "active_end_mmdd": "12-31",
                    "minimum_items": 3,
                    "summary_format": "Films for {{December}}",
                }
            )
        ],
    )
    with _gallery(newer):
        [use] = (await service.preset_uses.read_all()).uses
        assert use.changes == ["criteria", "minimum", "summary", "active dates"]
        taken = await service.preset_uses.review(
            PresetUseReview(collection_id=collection.id, take=True)
        )
        assert taken is not None
        assert (taken.preset_title, taken.changes) == ("Holidays", [])
        assert [use.changes for use in (await service.preset_uses.read_all()).uses] == [
            []
        ]

    detail = await service.reader.get(collection.id)
    assert detail.rule is not None
    assert {
        library.library_id: library.criteria for library in detail.rule.libraries
    } == (dict.fromkeys(("1:movies", "1:extra"), COMEDY))
    assert detail.rule.minimum_items == 3
    rule = detail.rule
    assert (rule.active_start_mmdd, rule.active_end_mmdd) == ("12-01", "12-31")
    assert rule.sort_title_format == "~{title}"
    assert detail.summary == "Films for {December}"


async def test_keeping_a_preset_item_leaves_it_and_compares_from_overturedbs_change(
    manager: Manager,
) -> None:
    service = manager.service
    collection = await add_collection(manager)
    [item] = holidays(groups=[]).collections
    newer = holidays(
        groups=[],
        collections=[item.model_copy(update={"criteria": {MediaType.MOVIE: COMEDY}})],
    )
    with _gallery(newer):
        await service.preset_uses.review(
            PresetUseReview(collection_id=collection.id, take=False)
        )
        assert [use.changes for use in (await service.preset_uses.read_all()).uses] == [
            []
        ]
    detail = await service.reader.get(collection.id)
    assert detail.rule is not None
    assert {
        library.library_id: library.criteria for library in detail.rule.libraries
    } == (dict.fromkeys(("1:movies", "1:extra"), ACTION))

    # An item OvertureDB drops stays as it is, and stops being tracked.
    with _gallery(holidays(collections=[])):
        [use] = (await service.preset_uses.read_all()).uses
        assert use.gone
        assert (
            await service.preset_uses.review(
                PresetUseReview(collection_id=collection.id, take=True)
            )
            is None
        )
        assert (await service.preset_uses.read_all()).uses == []
    assert (await service.reader.get(collection.id)).title == "Action Night"


async def test_a_set_from_a_preset_takes_overturedbs_new_set_in_its_own_libraries(
    manager: Manager,
) -> None:
    service = manager.service
    await add_items(manager, holidays(collections=[]))
    await save_group(manager, "Another")
    [group] = holidays().groups
    assert group.generator is not None
    newer = holidays(
        groups=[
            group.model_copy(
                update={
                    "generator": group.generator.model_copy(
                        update={"title_format": "The {value}s"}
                    )
                }
            )
        ]
    )
    with _gallery(newer):
        [use] = (await service.preset_uses.read_all()).uses
        assert (use.group, use.changes) == ("Decades", ["what the set makes"])
        await service.preset_uses.review(PresetUseReview(group="Decades", take=True))
    saved = await service.groups.policy("Decades")
    assert saved.generator is not None
    assert saved.generator.title_format == "The {value}s"
    assert set(saved.generator.library_ids) == {"1:movies", "1:extra"}


async def test_only_what_came_from_overturedb_is_tracked(manager: Manager) -> None:
    listing = await manager.service.presets.read_file(holidays(groups=[]))
    [item] = listing.items
    assert item.addition is not None
    added = await add(manager, item.addition)

    with pytest.raises(NotFoundError, match="not saved from a preset"):
        await manager.service.preset_uses.review(
            PresetUseReview(collection_id=added.collection_id, take=True)
        )


async def test_an_export_names_what_cannot_travel(manager: Manager) -> None:
    service = manager.service
    local = where(FilterField.FOLDER, FilterOperator.CONTAINS, "/media")
    async with manager.database.write_session() as session:
        session.add(
            CollectionGroup(
                name="Folders",
                generator=CollectionGenerator(
                    dimension=SetDimension.DECADE,
                    library_ids=["1:movies"],
                    criteria=local,
                ).model_dump(mode="json"),
            )
        )
        unmanaged = stored_collection(
            title="Unmanaged",
            server_item_id="u",
        )
        session.add(unmanaged)
        await session.flush()
    split = await save(
        manager,
        CollectionRuleWrite(
            libraries=[
                CollectionLibraryCriteria(library_id="1:movies", criteria=ACTION),
                CollectionLibraryCriteria(
                    library_id="1:extra",
                    criteria=where(FilterField.YEAR, FilterOperator.GTE, 2000),
                ),
            ]
        ),
        title="Split",
    )
    uploaded = await save(manager, library_rule(criteria=ACTION), title="Uploaded")
    async with manager.database.write_session() as session:
        row = await session.get_one(MediaCollection, uploaded.id)
        session.add(seed_asset(row, ServerAsset.POSTER, upload_hash="kept"))

    exported = await service.presets.export(
        PresetExportRequest(
            groups=["Folders", "Films"],
            collection_ids=[split.id, uploaded.id, unmanaged.id or 0],
        )
    )

    assert {(refusal.title, refusal.reason) for refusal in exported.refused} == {
        ("Folders", "It tests folder, which only this install has"),
        ("Split", "Its movie libraries select different titles"),
        ("Unmanaged", "Overture does not manage it"),
    }
    assert exported.warnings == [
        "Uploaded: uploaded and generated art stays on this install"
    ]
    assert exported.text is not None
    file = CollectionPresetFile.model_validate_json(exported.text)
    assert [(group.name, group.generator) for group in file.groups] == [("Films", None)]
    assert [collection.title for collection in file.collections] == ["Uploaded"]


async def test_a_library_that_is_gone_keeps_only_its_collection_out_of_a_file(
    manager: Manager,
) -> None:
    kept = await save(manager, library_rule(criteria=ACTION), title="Kept")
    lost = await save(manager, library_rule(ACTION, "1:shows"), title="Lost")
    async with manager.database.write_session() as session:
        library = await session.get_one(Library, ("1:shows", MediaType.SHOW))
        library.removed_at = utc_now()
        session.add(library)

    exported = await manager.service.presets.export(
        PresetExportRequest(collection_ids=[kept.id, lost.id])
    )

    assert exported.count == 1
    assert [(refusal.title, refusal.reason) for refusal in exported.refused] == [
        ("Lost", "It uses a library that is gone")
    ]


async def test_collections_sharing_a_title_cannot_share_a_file(
    manager: Manager,
) -> None:
    ids = [
        (await save(manager, library_rule(criteria=ACTION, library_id=library))).id
        for library in ("1:movies", "1:shows")
    ]

    with pytest.raises(InvalidRequestError, match="its own title"):
        await manager.service.presets.export(PresetExportRequest(collection_ids=ids))
    alone = await manager.service.presets.export(
        PresetExportRequest(collection_ids=ids[:1])
    )
    assert alone.count == 1


async def test_a_group_is_contributed_as_the_set_it_runs(manager: Manager) -> None:
    service = manager.service
    await add_items(manager, holidays(collections=[]))

    issue = await service.preset_uses.issue(PresetSubject(group="Decades"))

    assert issue.url is not None
    query = parse_qs(urlsplit(issue.url).query)
    assert query["preset_title"] == ["Decades"]
    file = json.loads(query["preset_file"][0])
    assert [group["name"] for group in file["groups"]] == ["Decades"]


async def test_a_preset_overturedb_withdraws_leaves_its_items_gone(
    manager: Manager,
) -> None:
    await add_collection(manager)

    with _gallery():
        [use] = (await manager.service.preset_uses.read_all()).uses

    assert (use.preset_title, use.gone) == (None, True)


async def test_a_collection_takes_a_changed_franchise_and_sort_title(
    manager: Manager,
) -> None:
    service = manager.service
    collection = await add_collection(manager)
    [item] = holidays().collections
    newer = holidays(
        collections=[
            item.model_copy(
                update={"tmdb_collection_id": 10, "sort_title_format": "!{title}"}
            )
        ]
    )
    with _gallery(newer):
        await service.preset_uses.review(
            PresetUseReview(collection_id=collection.id, take=True)
        )

    detail = await service.reader.get(collection.id)
    assert detail.tmdb_collection_id == 10
    rule = detail.rule
    assert rule is not None
    assert rule.sort_title_format == "!{title}"
    assert (rule.active_start_mmdd, rule.active_end_mmdd) == ("12-01", "12-26")


async def test_a_group_takes_a_changed_default_and_keeps_a_set_overturedb_drops(
    manager: Manager,
) -> None:
    service = manager.service
    await add_items(manager, holidays(collections=[]))
    [group] = holidays().groups
    for changes in ({"minimum_items": 4}, {"minimum_items": 4, "generator": None}):
        with _gallery(holidays(groups=[group.model_copy(update=changes)])):
            await service.preset_uses.review(
                PresetUseReview(group="Decades", take=True)
            )

    saved = await service.groups.policy("Decades")
    assert saved.minimum_items == 4
    assert saved.generator is not None


@pytest.mark.parametrize("published", [True, False])
async def test_a_collection_deleted_while_its_preset_is_read_leaves_no_use(
    manager: Manager, *, published: bool
) -> None:
    service = manager.service
    collection = await add_collection(manager)

    async def fetch() -> tuple[dict[str, Any], list[object]]:
        async with manager.database.write_session() as session:
            await session.delete(await session.get_one(MediaCollection, collection.id))
        return _bundle(*([holidays()] if published else []))

    with patch("overture.services.collections.presets.fetch_presets", fetch):
        kept = await service.preset_uses.review(
            PresetUseReview(collection_id=collection.id, take=False)
        )

    assert (kept is not None) is published
    async with manager.database.read_session() as session:
        assert (await session.exec(select(PresetUse))).all() == []
