"""Creating collections and sets: each is saved whole, or nothing of it is."""

lazy import asyncio
lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel import select

lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.preset_use import PresetUse
lazy from overture.domain import (
    ArtType,
    CollectionKind,
    CollectionOrder,
    CollectionPosterStyle,
    FilterField,
    FilterOperator,
    MediaType,
    SetDimension,
)
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.schemas.collection_additions import (
    CollectionAdditions,
    NewCollection,
    NewSet,
)
lazy from overture.schemas.collection_presets import (
    PortableCollection,
    PortableGroup,
    PortableSet,
    PresetArt,
    PresetImage,
    PresetPoster,
)
lazy from overture.schemas.collections import CollectionGenerator, CollectionGroupPolicy
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.separators import CollectionSeparators
lazy from overture.utils.errors import ConflictError
lazy from tests.helpers.collection_fakes import Manager, where
lazy from tests.helpers.collection_helpers import library_rule
lazy from tests.helpers.collection_workflows import (
    RefusedError,
    add,
    save,
    save_group,
    save_settings,
)
lazy from tests.helpers.waits import HANG_GUARD

ACTION = where(FilterField.GENRE, FilterOperator.IS, "Action")
SOURCE = PortableCollection(
    title="Action Night",
    collection_group="Weekend",
    criteria={MediaType.MOVIE: ACTION},
    art=PresetArt(
        poster=PresetPoster(url="https://image.tmdb.org/t/p/original/poster.jpg"),
        background=PresetImage(url="https://image.tmdb.org/t/p/original/back.jpg"),
    ),
)
WEEKEND = PortableGroup(
    name="Weekend",
    minimum_items=2,
    sort_title_format="{group} {title}",
    order_type=CollectionOrder.TITLE_ASC,
)


def night(**changes: Any) -> NewCollection:
    """A collection filled in from a preset, whose group has defaults."""
    fields: dict[str, Any] = {
        "kind": "collection",
        "title": "Action Night",
        "collection_group": "Weekend",
        "rule": library_rule(criteria=ACTION),
        "source": SOURCE,
        "source_group": WEEKEND,
        "preset_id": "nights",
    }
    return NewCollection(**fields | changes)


def decades(**changes: Any) -> NewSet:
    """A set of decades filled in from a preset."""
    fields: dict[str, Any] = {
        "kind": "set",
        "group": "Decades",
        "policy": CollectionGroupPolicy(
            minimum_items=1,
            generator=CollectionGenerator(
                dimension=SetDimension.DECADE, library_ids=["1:movies"]
            ),
        ),
        "source": PortableGroup(
            name="Decades",
            generator=PortableSet(
                dimension=SetDimension.DECADE, media_types=[MediaType.MOVIE]
            ),
        ),
        "preset_id": "decades",
    }
    return NewSet(**fields | changes)


async def stored(manager: Manager) -> tuple[list[str], list[str], list[str]]:
    """The groups, collections and preset items Overture holds."""
    async with manager.database.read_session() as session:
        groups = (await session.exec(select(CollectionGroup))).all()
        rows = (await session.exec(select(MediaCollection))).unique().all()
        uses = (await session.exec(select(PresetUse))).all()
    return (
        [group.name for group in groups],
        [row.title for row in rows],
        [use.item for use in uses],
    )


async def test_a_collection_is_saved_with_its_groups_defaults_preset_and_art(
    manager: Manager,
) -> None:
    added = await add(manager, night())

    assert (added.name, added.group, added.art_error) == (
        "Action Night",
        "Weekend",
        None,
    )
    assert await stored(manager) == (["Weekend"], ["Action Night"], ["Action Night"])
    policy = await manager.service.groups.policy("Weekend")
    assert (policy.minimum_items, policy.order_type) == (2, CollectionOrder.TITLE_ASC)
    detail = await manager.service.reader.get(added.collection_id or 0)
    # What it inherits is there from the start.
    assert (detail.sort_title, detail.order_type) == (
        "Weekend Action Night",
        CollectionOrder.TITLE_ASC,
    )
    assert manager.art.selections == [ArtType.POSTER, ArtType.BACKGROUND]


async def test_a_group_keeps_the_defaults_it_has_and_takes_the_rest(
    manager: Manager,
) -> None:
    await save_group(manager, "Weekend", minimum_items=5, visible_home=True)

    await add(manager, night())

    policy = await manager.service.groups.policy("Weekend")
    assert (policy.minimum_items, policy.visible_home) == (5, True)
    assert policy.sort_title_format == "{group} {title}"


async def test_a_collection_put_in_another_group_leaves_that_ones_defaults(
    manager: Manager,
) -> None:
    await add(manager, night(collection_group="Films"))

    assert await manager.service.groups.policy("Films") == CollectionGroupPolicy()
    assert (await stored(manager))[0] == ["Films"]


async def test_a_groups_new_defaults_reach_the_set_it_makes(manager: Manager) -> None:
    # The library has two titles from the 2000s and one from the 1990s.
    await save_settings(manager, collection_minimum_items=2)
    await save_group(manager, "Weekend", generator=decades().policy.generator)
    assert (await stored(manager))[1] == ["2000"]

    smaller = WEEKEND.model_copy(update={"minimum_items": 1})
    await add(manager, night(source_group=smaller))

    assert sorted((await stored(manager))[1]) == ["1990", "2000", "Action Night"]


async def test_a_groups_new_defaults_must_suit_what_it_holds(manager: Manager) -> None:
    animation = where(FilterField.GENRE, FilterOperator.IS, "Animation")
    await save(
        manager, library_rule(animation, "1:shows"), title="Shows", group="Weekend"
    )
    movies_only = {"order_type": CollectionOrder.DURATION_ASC}

    with pytest.raises(RefusedError, match="order"):
        await add(manager, night(source_group=WEEKEND.model_copy(update=movies_only)))


async def test_a_smart_collection_is_one_before_its_first_sync(
    manager: Manager,
) -> None:
    added = await add(manager, night(rule=library_rule(ACTION, smart=True)))

    detail = await manager.service.reader.get(added.collection_id or 0)
    assert detail.kind is CollectionKind.SMART


async def test_an_order_only_movies_have_suits_the_new_group_of_a_movie_collection(
    manager: Manager,
) -> None:
    order = CollectionOrder.DURATION_ASC

    await add(
        manager, night(source_group=WEEKEND.model_copy(update={"order_type": order}))
    )

    assert (await manager.service.groups.policy("Weekend")).order_type is order


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"collection_group": None}, "Choose a group"),
        (
            {
                "source_group": WEEKEND.model_copy(
                    update={"order_type": CollectionOrder.EPISODE_ADDED_DESC}
                )
            },
            "None of the media servers can order",
        ),
        ({"rule": library_rule(ACTION, "1:gone")}, "servers' libraries"),
        ({"title": "Taken"}, "already has a collection titled"),
        (
            {
                "title": "T" * 150,
                "source_group": WEEKEND.model_copy(
                    update={"sort_title_format": "{title} {title}"}
                ),
            },
            "at most 200 characters",
        ),
    ],
    ids=["group", "defaults", "library", "title", "template"],
)
async def test_a_refused_collection_leaves_nothing_and_the_others_saved(
    manager: Manager, changes: dict[str, Any], reason: str
) -> None:
    await save(manager, library_rule(criteria=ACTION), title="Taken")

    refused, other = (
        await manager.service.creator.add(
            [night(**changes), night(title="Other", collection_group="Films")]
        )
    ).items

    assert refused.collection_id is None
    assert reason in (refused.error or "")
    assert (other.error, other.collection_id is not None) == (None, True)
    assert await stored(manager) == (["Films"], ["Taken", "Other"], ["Action Night"])
    assert manager.art.selections == [ArtType.POSTER, ArtType.BACKGROUND]


async def test_a_collection_whose_preset_cannot_be_recorded_is_not_saved(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last thing stored takes back everything stored before it."""

    def fails(*_args: object) -> PresetUse:
        raise ConflictError("Not recorded")

    monkeypatch.setattr("overture.services.collections.creator.collection_use", fails)
    monkeypatch.setattr("overture.services.collections.creator.set_use", fails)

    added = await manager.service.creator.add([night(), decades()])

    assert [item.error for item in added.items] == ["Not recorded"] * 2
    assert await stored(manager) == ([], [], [])


async def test_art_that_cannot_be_fetched_leaves_its_collection_and_is_named(
    manager: Manager,
) -> None:
    manager.art.fail = True

    added = await add(manager, night())

    assert added.collection_id is not None
    assert (added.art_error or "").startswith("poster: ")
    assert "; background: " in (added.art_error or "")
    assert (await stored(manager))[1] == ["Action Night"]


async def test_a_collections_art_is_what_its_source_names(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    saves = AsyncMock()
    monkeypatch.setattr(manager.art, "save", saves)
    matte = PresetPoster(
        url="https://example.org/matte.jpg", style=CollectionPosterStyle.MATTE
    )

    added = await add(
        manager,
        night(source=SOURCE.model_copy(update={"art": PresetArt(poster=matte)})),
    )

    saves.assert_awaited_once_with(
        added.collection_id,
        ArtType.POSTER,
        SaveCollectionArtRequest(
            url=matte.url, poster_style=CollectionPosterStyle.MATTE
        ),
    )


async def test_art_a_source_does_not_give_is_left_unchosen(manager: Manager) -> None:
    for title, art in (("Bare", PresetArt()), ("None", None)):
        source = SOURCE.model_copy(update={"art": art})
        await add(manager, night(title=title, source=source, preset_id=None))

    assert manager.art.selections == []
    # Without the preset it is from, there are no changes to follow.
    assert (await stored(manager))[2] == []


async def test_a_set_is_saved_with_its_preset_and_makes_its_collections(
    manager: Manager,
) -> None:
    added = await add(manager, decades())

    assert (added.name, added.group, added.collection_id) == (
        "Decades",
        "Decades",
        None,
    )
    assert await stored(manager) == (["Decades"], ["1990", "2000"], ["Decades"])


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"group": "Weekend"}, "already splits by Decades"),
        (
            {
                "policy": CollectionGroupPolicy(
                    generator=CollectionGenerator(
                        dimension=SetDimension.DECADE, library_ids=["1:gone"]
                    )
                )
            },
            "servers' libraries",
        ),
    ],
    ids=["set", "library"],
)
async def test_a_refused_set_leaves_its_group_as_it_was(
    manager: Manager, changes: dict[str, Any], reason: str
) -> None:
    await add(manager, decades(group="Weekend"))
    before = await manager.service.groups.policy("Weekend"), await stored(manager)

    [refused] = (await manager.service.creator.add([decades(**changes)])).items

    assert reason in (refused.error or "")
    after = await manager.service.groups.policy("Weekend"), await stored(manager)
    assert after == before


async def test_a_set_refused_as_it_is_stored_leaves_no_group(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def taken(*_args: object) -> None:
        raise ConflictError("Its separator's title is taken")

    monkeypatch.setattr(CollectionSeparators, "refuse_taken", taken)

    added = await manager.service.creator.add([decades(), night()])

    assert [item.error for item in added.items] == [
        "Its separator's title is taken"
    ] * 2
    assert await stored(manager) == ([], [], [])


async def test_a_group_made_a_set_again_follows_only_the_new_ones_preset(
    manager: Manager,
) -> None:
    await add(manager, decades())
    await save_group(manager, "Decades", minimum_items=1)

    await add(manager, decades(source=None, preset_id=None))

    assert (await stored(manager))[2] == []


async def test_a_set_from_a_file_follows_no_preset(manager: Manager) -> None:
    await add(manager, decades(preset_id=None))

    assert (await stored(manager))[2] == []


@pytest.mark.parametrize("item", [night(), decades()], ids=["collection", "set"])
async def test_nothing_is_created_while_another_save_is_checked(
    manager: Manager, item: NewCollection | NewSet
) -> None:
    async with manager.asset_locks.acquire(COLLECTIONS_LOCK):
        adding = asyncio.create_task(add(manager, item))
        done, _ = await asyncio.wait({adding}, timeout=0.2)
        assert not done
        assert await stored(manager) == ([], [], [])
    async with asyncio.timeout(HANG_GUARD):
        await adding


def test_a_set_needs_what_it_makes_collections_for() -> None:
    with pytest.raises(ValueError, match="Choose what the set makes"):
        CollectionAdditions.model_validate(
            {"items": [{"kind": "set", "group": "Decades", "policy": {}}]}
        )
