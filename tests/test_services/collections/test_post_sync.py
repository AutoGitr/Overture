"""What follows a sync's members: art, themes, labels, tags and requests."""

lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    Destination,
    clear_selection,
    select_art,
    select_upload,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtGeneration,
    ArtStyle,
    ArtType,
    AssetStatus,
    AutoArtSource,
    CollectionPosterStyle,
    CopyState,
    DeliveryChannel,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import (
    ArtCandidate,
)
lazy from overture.schemas.collections import (
    ArrTagRead,
    CollectionRequest,
    CollectionRequestTitle,
    SetCollectionThemeRequest,
)
lazy from overture.schemas.criteria import (
    TmdbCollectionSource,
)
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.removal import AssetRemover
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UpstreamError,
)
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.collection_fakes import (
    FakeArrClient,
    FakeCollections,
    JellyfinProvider,
    Manager,
    beside,
    settings_row,
)
lazy from tests.helpers.collection_helpers import (
    behind,
    copy_id,
    library_rule,
    server_copy,
    sources,
    spanning_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    MOVIE_AND_SHOW,
    POPULAR,
    create,
    created,
    edit,
    group_sync,
    members,
    rewriting,
    save,
    save_group,
    save_settings,
    span_second_server,
    stored,
    stored_labels,
)
lazy from tests.helpers.factories import catalog_entry, seed_asset, seed_theme
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
)
lazy from tests.helpers.runtime_helpers import queued_targets


async def test_rule_sync_uses_shared_automatic_art_and_theme_pipelines(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    async with database.write_session() as session:
        await session.merge(
            settings_row(
                collection_auto_art=[AutoArtSource.OVERTUREDB, AutoArtSource.TMDB],
                collection_auto_match_theme=True,
            )
        )
        session.add(
            catalog_entry(
                "collection", tmdb_id=10, title="Saga", youtube_id_overturedb="a" * 11
            )
        )
    async with database.write_session() as session:
        await enable_catalog(session)
    await edit(
        manager,
        identity,
        rule=library_rule(sources(TmdbCollectionSource(collection_id=10))),
    )
    await manager.service.rules.sync(identity)
    assert manager.art.selections == [ArtType.POSTER, ArtType.BACKGROUND]
    assert queued_targets(manager.downloads)[0].collection_id == identity


async def test_auto_asset_failure_keeps_synced_members_and_records_the_failure(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await save_settings(
        manager, collection_auto_art=[AutoArtSource.OVERTUREDB, AutoArtSource.TMDB]
    )
    await edit(
        manager,
        identity,
        rule=library_rule(sources(TmdbCollectionSource(collection_id=10))),
    )
    manager.art.fail = True

    report, _ = await group_sync(manager, "Films")

    failed = "Automatic assets failed: Artwork source unavailable"
    assert [line for line in report.lines if "Saga" in line] == [
        "[Plex] Updated Saga - 0 added and 1 removed in Movies, leaving 2 titles",
        f"Error Saga - {failed}",
    ]
    detail = await manager.service.reader.get(identity)
    assert len(detail.member_ids) == 2
    assert detail.rule is not None
    assert detail.rule.last_error == failed
    assert not behind(detail)


async def test_a_failed_step_joins_what_the_servers_refused(manager: Manager) -> None:
    identity = await create(manager)
    await save_settings(manager, collection_auto_art=[AutoArtSource.TMDB])
    await edit(manager, identity, title="Saga again")
    manager.provider.rejected_updates = {"1"}
    manager.art.fail = True

    outcome = await manager.service.rules.sync(identity)

    assert outcome.errors == (
        "Server refused this update; "
        "Automatic assets failed: Artwork source unavailable"
    )
    detail = await manager.service.reader.get(identity)
    assert detail.rule is not None
    assert detail.rule.last_error == outcome.errors
    assert behind(detail)


async def test_a_new_collection_has_no_theme(manager: Manager) -> None:
    col = await created(manager, title="Theme Target")
    theme = col.assets.theme
    assert (theme.youtube_id, theme.status) == (None, AssetStatus.MISSING)


async def test_missing_titles_list_and_request_what_the_library_lacks(
    manager: Manager,
) -> None:
    collection = await created(manager, library_rule(POPULAR), title="Popular")
    assert (await manager.service.reader.get(collection.id)).lists_missing
    missing = await manager.service.arr.missing(collection.id)
    assert [
        (title.tmdb_id, title.title, title.requested) for title in missing.titles
    ] == [(99, "Missing 99", False)]
    assert missing.requestable
    with pytest.raises(InvalidRequestError, match="quality profile"):
        await manager.service.arr.request_missing(collection.id, CollectionRequest())
    await save_settings(manager, radarr_quality_profile_id=4)
    radarr = manager.radarr
    held = radarr.held
    radarr.held = []
    with pytest.raises(
        InvalidRequestError, match="holds none of this library's movies"
    ):
        await manager.service.arr.request_missing(collection.id, CollectionRequest())
    radarr.held = held
    result = await manager.service.arr.request_missing(
        collection.id, CollectionRequest()
    )
    assert (result.requested, result.present) == (1, 0)
    # The library's movie Radarr holds is in its movies folder, so requests go there.
    assert [
        (tmdb_id, request.root_folder, request.tag_ids)
        for tmdb_id, request in radarr.added
    ] == [(99, "/data/movies/", (77,))]
    assert radarr.tag_labels == ["overture"]
    already = await manager.service.arr.request_missing(
        collection.id,
        CollectionRequest(
            titles=[CollectionRequestTitle(tmdb_id=11, media_type=MediaType.MOVIE)]
        ),
    )
    assert (already.requested, already.present) == (0, 1)


async def test_a_library_that_cannot_be_requested_for_leaves_the_others_requested(
    manager: Manager,
) -> None:
    collection = await save(
        manager,
        spanning_rule(
            dict.fromkeys(("1:movies", "1:shows"), POPULAR), request_missing=True
        ),
    )
    await save_settings(
        manager, radarr_quality_profile_id=4, sonarr_quality_profile_id=4
    )

    result = await manager.service.arr.request_missing(
        collection.id, CollectionRequest()
    )

    assert (result.requested, len(manager.radarr.added)) == (1, 1)
    [refused] = result.errors
    assert "holds none of this library's shows yet" in refused
    # A sync says so too, rather than passing for one that requested everything.
    outcome = await manager.service.rules.sync(collection.id)
    assert outcome.failed_steps == [f"Request missing failed: {refused}"]
    assert len(manager.radarr.added) == 2


async def test_a_sync_labels_tags_requests_and_orders_home(manager: Manager) -> None:
    await save_settings(manager, radarr_quality_profile_id=4)
    collection = await save(
        manager,
        library_rule(
            POPULAR,
            member_label="{title} members",
            arr_tag="{group}",
            request_missing=True,
            home_order=1,
            visible_home=True,
        ),
        title="Popular",
        group="Charts",
    )
    await manager.service.rules.sync(collection.id)
    assert any(
        label == "Popular members" for label, _, _ in manager.provider.synced_labels
    )
    radarr = manager.radarr
    assert [tmdb_id for tmdb_id, _ in radarr.added] == [99]
    # Members Radarr holds get the tag; the fake holds only First.
    assert radarr.tag_edits == [(77, [], True), (77, [1], False)]
    assert manager.provider.hub_orders[-1] == ("1:movies", ["1"])


async def test_home_holds_each_librarys_promoted_collections_in_their_order(
    manager: Manager,
) -> None:
    async def promoted(
        title: str, library_id: str = "1:movies", group: str = "Films", **rule: Any
    ) -> int:
        return (
            await created(
                manager,
                library_rule(titles(11), library_id, **{"visible_home": True, **rule}),
                title=title,
                group=group,
            )
        ).id

    last = await promoted("Last", home_order=3)
    second = await promoted("B", home_order=1)
    first = await promoted("A", home_order=1)
    await promoted("Hidden", home_order=2, visible_home=False)
    await promoted("Unordered")
    # Another library may hold a collection of the same title in the same place.
    await promoted("A", "1:shows", home_order=1)
    await save_group(manager, "Ranked", home_order=2)
    # Plex lists it with the rest of Home wherever it is promoted.
    shared = await promoted(
        "Shared", group="Ranked", visible_home=False, visible_shared=True
    )
    recommended = await promoted(
        "Recommended", group="Ranked", visible_home=False, visible_library=True
    )

    assert not (await manager.service.rules.sync(last)).errors

    assert manager.provider.hub_orders[-1] == (
        "1:movies",
        [
            copy_id(await stored(manager, identity))
            for identity in (first, second, recommended, shared, last)
        ],
    )


async def test_collections_sharing_an_arr_tag_keep_each_others_members(
    manager: Manager,
) -> None:
    """Radarr accepts a-z, 0-9 and -, so both templates render one tag."""
    holder = await save(
        manager, library_rule(titles(11), arr_tag="Shared Tag"), title="Holder"
    )
    other = await save(
        manager, library_rule(titles(12), arr_tag="shared-tag"), title="Other"
    )
    await manager.service.rules.sync(holder.id)
    await manager.service.rules.sync(other.id)

    radarr = manager.radarr
    assert radarr.tag_labels == ["shared-tag", "shared-tag"]
    # Radarr holds only First, which the holder keeps tagged.
    assert all(not ids for _, ids, add in radarr.tag_edits if not add)


async def test_collections_sharing_a_label_keep_each_others_members(
    manager: Manager,
) -> None:
    """A group's own label, which its separator gives no members, stays on them all."""
    first = await save(manager, library_rule(titles(11)), title="First one")
    await save(manager, library_rule(titles(12)), title="Second one")
    await save_group(manager, "Films", member_label="{group}", separator=True)

    for _ in range(2):
        await group_sync(manager, "Films")

    async def labelled() -> list[str]:
        held = await stored_labels(manager)
        return [server_id for server_id, labels in held.items() if "Films" in labels]

    [leaving, staying] = await labelled()
    assert leaving == manager.provider.members["1"][0]
    # One that leaves loses it, though the others keep theirs.
    await edit(manager, first.id, rule=library_rule(titles(12)))
    await manager.service.rules.sync(first.id)
    assert await labelled() == [staying]


async def test_a_title_no_tag_can_hold_leaves_other_collections_tags_alone(
    manager: Manager,
) -> None:
    await save(manager, library_rule(titles(12), arr_tag="{title}"), title="日本")
    holder = await save(
        manager, library_rule(titles(11), arr_tag="{title}"), title="Holder"
    )

    outcome = await manager.service.rules.sync(holder.id)

    assert not outcome.failed_steps
    assert manager.radarr.tag_labels == ["holder"]


async def test_a_failed_effect_is_recorded_after_members_sync(
    manager: Manager,
) -> None:
    collection = await save(
        manager, library_rule(POPULAR, request_missing=True), title="Popular"
    )
    outcome = await manager.service.rules.sync(collection.id)
    detail = await manager.service.reader.get(collection.id)
    assert [member.title for member in await members(manager, detail)] == [
        "Second",
        "Manual",
    ]
    assert detail.rule is not None
    assert "quality profile" in (detail.rule.last_error or "")
    assert outcome.errors == detail.rule.last_error


async def test_a_new_copy_receives_the_saved_art_and_theme(manager: Manager) -> None:
    identity = await create(manager, [manager.ids[0]])
    async with rewriting(manager, identity) as row:
        select_art(
            row,
            ServerAsset.POSTER,
            PublicArtUrl("https://example.test/poster.jpg"),
            poster_style=CollectionPosterStyle.INDIVIDUAL,
        )
    await edit(manager, identity, rule=MOVIE_AND_SHOW)

    await manager.service.rules.sync(identity)

    assert manager.art.selections == [ArtType.POSTER]


async def test_automatic_art_keeps_an_upload_and_generates_a_missing_poster(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    async with database.write_session() as session:
        await session.merge(
            settings_row(
                collection_auto_art=[
                    AutoArtSource.OVERTUREDB,
                    AutoArtSource.TMDB,
                    AutoArtSource.GENERATE,
                ]
            )
        )
        row = await CollectionRepository(session).get(identity)
        assert row is not None
        # An uploaded background every copy already shows.
        seed_asset(
            row, ServerAsset.BACKGROUND, upload_hash="b" * 64, file_hash="b" * 64
        )
        session.add(row)
    manager.art.selections.clear()

    await manager.service.rules.sync(identity)

    # Only the empty poster is matched; the uploaded background stays chosen.
    assert manager.art.selections == [ArtType.POSTER]
    manager.art.fail = True
    manager.art.selections.clear()
    await save_group(
        manager, "Films", auto_art=[AutoArtSource.GENERATE], generated_title_only=True
    )
    async with rewriting(manager, identity) as row:
        clear_selection(row, ServerAsset.POSTER)
    manager.art.fail = False
    await manager.service.rules.sync(identity)
    assert manager.art.selections == [ArtType.POSTER]
    assert manager.art.generated == [ArtType.POSTER]
    # The group says its generated posters show the title alone.
    assert manager.art.title_only == [True]


@pytest.mark.parametrize(
    ("auto_art", "urls"),
    [
        (
            [AutoArtSource.OVERTUREDB, AutoArtSource.TMDB],
            ["https://overturedb.test/a.jpg"],
        ),
        ([AutoArtSource.TMDB], ["https://example.test/poster.jpg"]),
        ([AutoArtSource.OVERTUREDB], ["https://overturedb.test/a.jpg"]),
        (
            [AutoArtSource.MEDIUX, AutoArtSource.TMDB],
            ["https://mediux.test/a.jpg"],
        ),
        (
            [AutoArtSource.TMDB, AutoArtSource.OVERTUREDB],
            ["https://example.test/poster.jpg"],
        ),
        # Generating stops the order, so a source after it is never asked.
        ([AutoArtSource.GENERATE, AutoArtSource.OVERTUREDB], [None]),
        ([], []),
    ],
)
async def test_automatic_art_takes_the_first_source_in_its_order(
    manager: Manager,
    auto_art: list[AutoArtSource],
    urls: list[str | None],
) -> None:
    identity = await create(manager)
    await save_settings(
        manager, collection_auto_art=auto_art, collection_backgrounds=False
    )
    manager.art.offered = {
        "overturedb": [ArtCandidate(url="https://overturedb.test/a.jpg")],
        "mediux": [ArtCandidate(url="https://mediux.test/a.jpg")],
        **manager.art.offered,
    }
    manager.art.urls.clear()

    await manager.service.rules.sync(identity)

    assert manager.art.urls == urls


async def test_automatic_art_never_takes_the_servers_own_art_and_generates_without_any(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await save_settings(
        manager,
        collection_auto_art=[AutoArtSource.OVERTUREDB, AutoArtSource.GENERATE],
        collection_backgrounds=False,
    )
    manager.art.selections.clear()
    manager.art.urls.clear()

    await manager.service.rules.sync(identity)

    assert manager.art.urls == [None]
    assert manager.art.generated == [ArtType.POSTER]


@pytest.mark.parametrize("backgrounds", [True, False])
async def test_automatic_generation_titles_posters_and_generates_backgrounds_it_needs(
    manager: Manager, backgrounds: bool
) -> None:
    identity = await create(manager)
    await save_settings(
        manager,
        collection_auto_art=[AutoArtSource.GENERATE],
        collection_backgrounds=backgrounds,
    )
    manager.art.selections.clear()

    await manager.service.rules.sync(identity)

    wanted = [ArtType.POSTER, ArtType.BACKGROUND] if backgrounds else [ArtType.POSTER]
    assert manager.art.generated == wanted
    detail = await manager.service.reader.get(identity)
    assert detail.assets.background.needed is backgrounds
    if not backgrounds:
        assert detail.assets.background.status is AssetStatus.COMPLETE


async def test_deleting_only_the_servers_theme_keeps_the_choice(
    manager: Manager, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = await create(manager)
    async with database.write_session() as session:
        row = await session.get(MediaCollection, identity)
        assert row is not None
        session.add(seed_theme(row, "abcdefghijk"))
    monkeypatch.setattr(AssetRemover, "delete_collection_theme", AsyncMock())

    await manager.service.themes.remove(
        identity, AssetRemoval(forget=False, delete_from_server=True)
    )

    detail = await manager.service.reader.get(identity)
    assert detail.assets.theme.youtube_id == "abcdefghijk"


async def test_deleting_jellyfins_theme_marks_no_upload(
    manager: Manager,
    keyed_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure(keyed_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    provider = JellyfinProvider(keyed_config)
    collections = FakeCollections(provider)
    collections.themes = DeliveryChannel.FILE
    provider.collections = collections
    jellyfin = beside(manager, keyed_config, provider)
    identity = (await created(jellyfin, title="Box set")).id
    with pytest.raises(ConflictError, match="folder"):
        await jellyfin.service.themes.queue(
            identity, SetCollectionThemeRequest(youtube_id="abcdefghijk")
        )
    monkeypatch.setattr(AssetRemover, "delete_collection_theme", AsyncMock())

    await jellyfin.service.themes.remove(
        identity, AssetRemoval(forget=False, delete_from_server=True)
    )

    detail = await jellyfin.service.reader.get(identity)
    assert detail.assets.theme.youtube_id is None


async def test_requests_pass_over_what_an_unset_app_or_a_leaving_library_would_need(
    manager: Manager, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = await created(
        manager,
        spanning_rule(dict.fromkeys(("1:movies", "1:shows"), POPULAR)),
        title="Popular",
    )
    await save_settings(manager, radarr_quality_profile_id=4)
    assert (await manager.service.arr.options(MediaType.MOVIE)).quality_profiles == [
        ArrTagRead(id=4, label="HD")
    ]
    # The shows leave the rule, while their copy waits for the next sync.
    await edit(manager, detail.id, rule=library_rule(POPULAR))
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, detail.id)
        row.copies.append(
            server_copy(
                "1:shows", "shows-copy", media_type=MediaType.SHOW, criteria=None
            )
        )
        session.add(row)
    missing = await manager.service.arr.missing(detail.id)
    assert {title.media_type for title in missing.titles} == {MediaType.MOVIE}
    shows = CollectionRequest(
        titles=[CollectionRequestTitle(media_type=MediaType.SHOW, tmdb_id=99)]
    )
    passed_over = await manager.service.arr.request_missing(detail.id, shows)
    assert (passed_over.requested, passed_over.present) == (0, 0)

    with monkeypatch.context() as patched:
        patched.setattr(
            manager.radarr,
            "add",
            AsyncMock(side_effect=UpstreamError("Radarr refused the request")),
        )
        with pytest.raises(UpstreamError, match="Radarr refused"):
            await manager.service.arr.request_missing(detail.id, CollectionRequest())
    monkeypatch.setattr(FakeArrClient, "configured", False)
    nothing = await manager.service.arr.request_missing(detail.id, CollectionRequest())
    assert (nothing.requested, nothing.present) == (0, 0)
    with pytest.raises(ConflictError, match="Set RADARR_URL"):
        await manager.service.arr.request_missing(
            detail.id,
            CollectionRequest(
                titles=[CollectionRequestTitle(media_type=MediaType.MOVIE, tmdb_id=99)]
            ),
        )


async def test_what_follows_a_sync_passes_over_what_cannot_take_it(
    manager: Manager,
) -> None:
    """A server that is gone, and another library's collection."""
    await created(
        manager, library_rule(titles(11), "1:shows"), title="Elsewhere", group="Charts"
    )
    popular = await save(
        manager,
        spanning_rule(
            dict.fromkeys(("1:movies", "1:shows"), POPULAR),
            member_label="{title}",
            home_order=1,
            visible_home=True,
        ),
        title="Popular",
        group="Charts",
    )
    await span_second_server(manager, popular.id)
    await manager.service.rules.sync(popular.id)

    assert [label for label, _, _ in manager.provider.synced_labels] == ["Popular"]


async def test_shows_are_neither_tagged_nor_requested_without_sonarr(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_settings(manager, radarr_quality_profile_id=4)

    def is_radarr(client: FakeArrClient) -> bool:
        return client is manager.radarr

    monkeypatch.setattr(FakeArrClient, "configured", property(is_radarr))

    await created(
        manager,
        spanning_rule(
            dict.fromkeys(("1:movies", "1:shows"), POPULAR),
            arr_tag="{group}",
            request_missing=True,
        ),
        title="Popular",
        group="Charts",
    )

    assert [tmdb_id for tmdb_id, _ in manager.radarr.added] == [99]
    assert manager.radarr.tag_labels == ["charts", "overture"]


@pytest.mark.parametrize("delivered", [True, False])
async def test_a_sync_sends_the_chosen_theme_to_a_copy_without_it(
    manager: Manager, *, delivered: bool
) -> None:
    identity = await create(manager)
    async with rewriting(manager, identity) as row:
        seed_theme(
            row,
            "abcDEF123_4",
            file_hash="held" if delivered else None,
            destination=Destination(TEST_SERVER_ID, "1", DeliveryChannel.UPLOAD),
            uploaded_as="theme" if delivered else None,
        )

    await manager.service.rules.sync(identity)

    assert len(queued_targets(manager.downloads)) == (0 if delivered else 1)


async def test_a_sync_regenerates_the_art_overture_drew(manager: Manager) -> None:
    identity = await create(manager)
    async with rewriting(manager, identity) as row:
        select_upload(
            row,
            ServerAsset.POSTER,
            "kept",
            generated=ArtGeneration(ArtStyle.DARK, title_only=False),
        )
    regenerate = AsyncMock()
    manager.art.regenerate = regenerate

    await manager.service.rules.sync(identity)

    regenerate.assert_awaited_once()


async def test_a_franchise_without_a_catalog_theme_queues_none(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    async with database.write_session() as session:
        await session.merge(settings_row(collection_auto_match_theme=True))
        session.add(catalog_entry("collection", tmdb_id=10, title="Saga"))
        await enable_catalog(session)
        row = await session.get_one(MediaCollection, identity)
        row.tmdb_collection_id = 10
        session.add(row)

    await manager.service.rules.sync(identity)

    assert queued_targets(manager.downloads) == []


async def test_a_collection_left_as_it_is_gets_no_art(manager: Manager) -> None:
    identity = await create(manager)
    await save_settings(
        manager, collection_auto_art=[AutoArtSource.TMDB], collection_minimum_items=9
    )

    outcome = await manager.service.rules.sync(identity)

    assert outcome.skipped
    assert manager.art.selections == []


async def test_a_copy_found_gone_while_its_art_is_fetched_is_not_called_synced(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = (await save(manager, MOVIE_AND_SHOW)).id
    await save_settings(manager, collection_auto_art=[AutoArtSource.TMDB])

    async def forgotten(collection_id: int, _art_type: ArtType) -> None:
        async with manager.database.write_session() as session:
            repository = CollectionRepository(session)
            row = await repository.get(collection_id)
            assert row is not None
            await repository.forget_copies(collection_id, {stored_id(row.copies[0])})
        raise NotFoundError("The copy is gone")

    monkeypatch.setattr(manager.art, "found", forgotten)

    await manager.service.rules.sync(identity)

    copies = (await manager.service.reader.get(identity)).copies
    assert [(copy.server_item_id, copy.state) for copy in copies] == [
        ("2", CopyState.SYNCED),
        (None, CopyState.BEHIND),
    ]


async def test_a_collection_deleted_while_its_art_is_fetched_keeps_no_error(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = await create(manager)
    await save_settings(manager, collection_auto_art=[AutoArtSource.TMDB])

    async def deleted(collection_id: int, _art_type: ArtType) -> None:
        await manager.service.editor.delete(collection_id)
        raise NotFoundError("The collection is gone")

    monkeypatch.setattr(manager.art, "found", deleted)

    outcome = await manager.service.rules.sync(identity)

    assert outcome.errors == "Automatic assets failed: The collection is gone"
    assert await manager.service.reader.listed() == []
