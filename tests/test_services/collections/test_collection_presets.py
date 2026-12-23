"""Portable collection files: the gallery, files read from disk, and exports.

Each collection and set of a file fills the create form, which saves it as any
other; these tests save every OvertureDB preset the way the form sends it.
"""

lazy import json
lazy import os
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import AsyncMock, patch
lazy from urllib.parse import parse_qs, urlsplit

lazy import pytest
lazy from sqlmodel import select

lazy from overture.collection_rules.formats import literal_template
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.preset_use import PresetUse
lazy from overture.domain import (
    FilterField,
    FilterOperator,
    Integration,
    MediaType,
    PresetCategory,
    ServerAsset,
    SetDimension,
    SourceType,
)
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
    PresetUseCreate,
    PresetUseReview,
)
lazy from overture.schemas.collections import (
    CollectionCreate,
    CollectionGenerator,
    CollectionGroupPolicy,
    CollectionLibraryCriteria,
    CollectionRuleWrite,
)
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.services.catalog import issue as catalog_issue
lazy from overture.services.collections.sources import source_integration
lazy from overture.utils.errors import InvalidRequestError, NotFoundError, UpstreamError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Manager,
    where,
)
lazy from tests.helpers.collection_helpers import library_rule, stored_collection
lazy from tests.helpers.collection_workflows import choose, save
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.sync_helpers import RecordedReport

ROOT = Path(__file__).resolve().parents[3]
OVERTUREDB = Path(os.environ.get("OVERTUREDB_DIR", ROOT.parent / "OvertureDB"))
POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"
BACKGROUND = "https://image.tmdb.org/t/p/original/background.jpg"
ACTION = where(FilterField.GENRE, FilterOperator.IS, "Action")
#: The Plex libraries of the management tests, by the media type each holds.
LIBRARIES = {MediaType.MOVIE: "1:movies", MediaType.SHOW: "1:shows"}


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
    await service.groups.save_policy(
        "Decades",
        CollectionGroupPolicy(
            minimum_items=2,
            generator=CollectionGenerator(
                dimension=SetDimension.DECADE, library_ids=["1:movies"]
            ),
        ),
        new_set=True,
    )
    await service.groups.sync("Decades", RecordedReport())
    action = await service.editor.create(
        CollectionCreate(
            title="Action",
            collection_group="Decades",
            rule=library_rule(criteria=ACTION, minimum_items=1, request_missing=True),
        )
    )
    local = await service.editor.create(
        CollectionCreate(
            collection_group="Films",
            title="Local",
            rule=library_rule(
                criteria=where(FilterField.FOLDER, FilterOperator.CONTAINS, "/media")
            ),
        )
    )
    labelled = await service.editor.create(
        CollectionCreate(
            collection_group="Films",
            title="Labelled",
            rule=library_rule(
                criteria=where(FilterField.LABEL, FilterOperator.IS, "x")
            ),
        )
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
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    subject = PresetSubject(collection_id=collection.id)

    issue = await service.preset_uses.issue(subject)
    assert issue.url is not None
    query = parse_qs(urlsplit(issue.url).query)
    assert query["template"] == ["preset.yml"]
    assert query["preset_title"] == ["Action Night"]
    file = json.loads(query["preset_file"][0])
    assert [entry["title"] for entry in file["collections"]] == ["Action Night"]
    assert issue.notes == ["Describe the preset and choose its category"]

    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Action Night", collection_id=collection.id
            )
        )
    # A file too long for a link is attached by hand instead.
    monkeypatch.setattr(catalog_issue, "MAX_ISSUE_URL_LENGTH", 200)
    issue = await service.preset_uses.issue(subject)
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
    # Charts come before Seasonal; what cannot be read comes last.
    first, second, third, fourth = gallery.presets
    assert first.id == "charts"
    assert second.id == "holidays"
    assert second.file == holidays()
    assert second.setup == []
    assert second.preview_url == "https://image.tmdb.org/t/p/w342/poster.jpg"
    assert {(third.id, third.problem), (fourth.id, fourth.problem)} == {
        ("newer", "Needs a newer version of Overture"),
        ("unknown", "Needs a newer version of Overture"),
    }

    with patch(
        "overture.services.collections.presets.fetch_presets",
        AsyncMock(
            side_effect=UpstreamError("OvertureDB's presets could not be downloaded")
        ),
    ):
        failed = await manager.service.presets.gallery()
    assert failed.error == "OvertureDB's presets could not be downloaded"
    assert failed.presets == []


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


def test_sources_name_the_integration_they_read() -> None:
    assert source_integration(SourceType.TMDB_ITEM) is None
    assert source_integration(SourceType.TMDB_CHART) is Integration.TMDB
    assert source_integration(SourceType.MDBLIST) is Integration.MDBLIST
    assert source_integration(SourceType.RADARR_TAG) is Integration.RADARR
    assert source_integration(SourceType.SONARR_TAG) is Integration.SONARR


async def test_a_file_read_from_disk_is_listed_as_a_preset_is(
    manager: Manager,
) -> None:
    listing = manager.service.presets.read_file(holidays(preset=None))
    assert (listing.id, listing.preset, listing.file) == (
        "file",
        None,
        holidays(preset=None),
    )
    assert listing.setup == []


def _template(template: str | None, text: str | None) -> str | None:
    """A preset's template, or the one that keeps its *text* as it is."""
    return template or (literal_template(text) if text else None)


def _form_bodies(
    file: CollectionPresetFile,
) -> tuple[list[tuple[str, CollectionGroupPolicy, bool]], list[CollectionCreate]]:
    """The groups and collections the create form saves for each item of *file*.

    A set and a group's defaults are saved as the group; each collection takes
    every library of the media types it has criteria for, and its group, or
    one picked when it names none.
    """
    groups = [
        (
            group.name,
            CollectionGroupPolicy(
                **group.model_dump(exclude={"name", "generator"}),
                generator=CollectionGenerator(
                    **group.generator.model_dump(exclude={"media_types"}),
                    library_ids=[
                        LIBRARIES[kind] for kind in group.generator.media_types
                    ],
                )
                if group.generator
                else None,
            ),
            group.generator is not None,
        )
        for group in file.groups
    ]
    collections = [
        CollectionCreate(
            title=collection.title,
            tmdb_collection_id=collection.tmdb_collection_id,
            # A preset may leave the group to the person adding it, who picks one.
            collection_group=collection.collection_group or "Picked",
            rule=CollectionRuleWrite(
                **collection.model_dump(
                    include=set(CollectionRuleWrite.model_fields)
                    - {"sort_title_format", "summary_format"}
                ),
                sort_title_format=_template(
                    collection.sort_title_format, collection.sort_title
                ),
                summary_format=_template(collection.summary_format, collection.summary),
                libraries=[
                    CollectionLibraryCriteria(
                        library_id=LIBRARIES[kind], criteria=criteria
                    )
                    for kind, criteria in collection.criteria.items()
                ],
            ),
        )
        for collection in file.collections
    ]
    return groups, collections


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
    """Each published preset fills a form a Plex server with both media types saves."""
    groups, collections = _form_bodies(CollectionPresetFile.model_validate_json(text))
    for name, policy, new_set in groups:
        await manager.service.groups.save_policy(name, policy, new_set=new_set)
    for body in collections:
        await manager.service.editor.create(body)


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


COMEDY = where(FilterField.GENRE, FilterOperator.IS, "Comedy")


async def test_a_collection_from_a_preset_takes_only_what_overturedb_changed(
    manager: Manager,
) -> None:
    service = manager.service
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    with _gallery(holidays()):
        recorded = await service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Action Night", collection_id=collection.id
            )
        )
        assert (recorded.preset_title, recorded.changes) == ("Holidays", [])
        unchanged = await service.preset_uses.read_all()
    assert [(use.collection_id, use.changes) for use in unchanged.uses] == [
        (collection.id, [])
    ]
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
                    "summary": "Films for {December}",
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
        assert taken.changes == []
        assert [use.changes for use in (await service.preset_uses.read_all()).uses] == [
            []
        ]

    detail = await service.reader.get(collection.id)
    assert detail.rule is not None
    assert [library.criteria for library in detail.rule.libraries] == [COMEDY]
    assert detail.rule.minimum_items == 3
    assert (detail.active_start_mmdd, detail.active_end_mmdd) == ("12-01", "12-31")
    assert detail.sort_title_format == "~{title}"
    # A preset's summary is kept as it is written, braces included.
    assert detail.summary == "Films for {December}"


async def test_keeping_a_preset_item_leaves_it_and_compares_from_overturedbs_change(
    manager: Manager,
) -> None:
    service = manager.service
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Action Night", collection_id=collection.id
            )
        )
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
    assert [library.criteria for library in detail.rule.libraries] == [ACTION]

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
    [(name, policy, new_set)], _ = _form_bodies(holidays(collections=[]))
    await service.groups.save_policy(name, policy, new_set=new_set)
    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(preset_id="holidays", item="Decades", group="Decades")
        )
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
    assert saved.generator.library_ids == ["1:movies"]


async def test_only_a_preset_item_overturedb_publishes_is_tracked(
    manager: Manager,
) -> None:
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await manager.service.editor.create(body)
    with _gallery(holidays()), pytest.raises(NotFoundError, match="no Easter"):
        await manager.service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Easter", collection_id=collection.id
            )
        )
    with pytest.raises(NotFoundError, match="not saved from a preset"):
        await manager.service.preset_uses.review(
            PresetUseReview(collection_id=collection.id, take=True)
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
            title="Unmanaged", server_item_id="u", last_synced_at=utc_now()
        )
        session.add(unmanaged)
        await session.flush()
    split = await service.editor.create(
        CollectionCreate(
            title="Split",
            collection_group="Films",
            rule=CollectionRuleWrite(
                libraries=[
                    CollectionLibraryCriteria(library_id="1:movies", criteria=ACTION),
                    CollectionLibraryCriteria(
                        library_id="1:extra",
                        criteria=where(FilterField.YEAR, FilterOperator.GTE, 2000),
                    ),
                ]
            ),
        )
    )
    uploaded = await service.editor.create(
        CollectionCreate(
            title="Uploaded",
            collection_group="Films",
            rule=library_rule(criteria=ACTION),
        )
    )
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
        (
            await manager.service.editor.create(
                CollectionCreate(
                    title="Saga",
                    collection_group="Films",
                    rule=library_rule(criteria=ACTION, library_id=library),
                )
            )
        ).id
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
    [(name, policy, new_set)], _ = _form_bodies(holidays(collections=[]))
    await service.groups.save_policy(name, policy, new_set=new_set)

    issue = await service.preset_uses.issue(PresetSubject(group="Decades"))

    assert issue.url is not None
    query = parse_qs(urlsplit(issue.url).query)
    assert query["preset_title"] == ["Decades"]
    file = json.loads(query["preset_file"][0])
    assert [group["name"] for group in file["groups"]] == ["Decades"]


async def test_a_collection_saved_from_another_item_tracks_that_one(
    manager: Manager,
) -> None:
    service = manager.service
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    [item] = holidays().collections
    both = holidays(
        collections=[item, item.model_copy(update={"title": "Comedy Night"})]
    )
    with _gallery(both):
        for title in ("Action Night", "Comedy Night"):
            await service.preset_uses.record(
                PresetUseCreate(
                    preset_id="holidays", item=title, collection_id=collection.id
                )
            )
        [use] = (await service.preset_uses.read_all()).uses
    assert use.item == "Comedy Night"

    # A preset OvertureDB withdraws whole leaves its items gone as well.
    with _gallery():
        [use] = (await service.preset_uses.read_all()).uses
    assert use.gone


async def test_a_collection_takes_a_changed_franchise_and_sort_title(
    manager: Manager,
) -> None:
    service = manager.service
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Action Night", collection_id=collection.id
            )
        )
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
    assert detail.sort_title_format == "!{title}"
    assert (detail.active_start_mmdd, detail.active_end_mmdd) == ("12-01", "12-26")


async def test_a_group_takes_a_changed_default_and_keeps_a_set_overturedb_drops(
    manager: Manager,
) -> None:
    service = manager.service
    [(name, policy, new_set)], _ = _form_bodies(holidays(collections=[]))
    await service.groups.save_policy(name, policy, new_set=new_set)
    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(preset_id="holidays", item="Decades", group="Decades")
        )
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
    _, [body] = _form_bodies(holidays(groups=[]))
    collection = await service.editor.create(body)
    with _gallery(holidays()):
        await service.preset_uses.record(
            PresetUseCreate(
                preset_id="holidays", item="Action Night", collection_id=collection.id
            )
        )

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
