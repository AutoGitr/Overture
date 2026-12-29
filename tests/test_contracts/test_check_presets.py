"""What Overture answers OvertureDB's workflow about a contributed preset."""

lazy import copy
lazy import json
lazy from typing import Any

lazy import pytest

lazy from scripts.check_presets import answer


def _condition(field: str, value: object, **extra: object) -> dict[str, Any]:
    return {"kind": "field", "field": field, "operator": "is", "value": value} | extra


def _source(**source: object) -> dict[str, Any]:
    return {"kind": "source", "source": source}


def _preset(**contents: object) -> dict[str, Any]:
    """A contributed file: its form says how it describes itself."""
    description: dict[str, Any] = {
        "id": "holidays",
        "title": "Holidays",
        "description": "Holiday titles.",
        "category": "seasonal",
        "tags": [],
    }
    return {"preset_version": 2, "preset": description, **contents}


def _collection(**criteria: dict[str, Any]) -> dict[str, Any]:
    """A preset of one collection, by the condition on each media type."""
    conditions = {kind: {"conditions": [test]} for kind, test in criteria.items()}
    return _preset(collections=[{"title": "Christmas", "criteria": conditions}])


def _set(**generator: object) -> dict[str, Any]:
    return _preset(groups=[{"name": "Sets", "generator": generator}])


def _published(preset: dict[str, Any]) -> tuple[dict[str, Any], object]:
    answered = answer(json.dumps(preset))
    assert "error" not in answered, answered
    return json.loads(str(answered["text"])), answered["requires"]


def test_a_preset_is_kept_as_given_with_the_media_types_it_holds() -> None:
    given = _collection(
        show=_source(type="mdblist", identifiers=["a/b"]),
        movie=_condition("tmdb_keyword", "christmas"),
    )
    kept, requires = _published(given)
    expected = copy.deepcopy(given)
    expected["preset"]["media_types"] = ["movie", "show"]
    assert kept == expected
    assert requires == ["mdblist", "tmdb"]


@pytest.mark.parametrize(
    ("preset", "smart", "requires"),
    [
        (_collection(movie=_condition("genre", "Drama")), True, []),
        (_collection(movie=_condition("tmdb_keyword", "xmas")), False, ["tmdb"]),
        (_collection(movie=_source(type="tmdb_item", tmdb_ids=[1])), False, []),
        (_set(dimension="decade", media_types=["movie"]), True, []),
        (_set(dimension="network", media_types=["show"]), False, ["tmdb"]),
        (_set(dimension="franchise", media_types=["movie"]), False, ["tmdb"]),
        (
            _set(
                dimension="decade",
                media_types=["movie"],
                criteria={"conditions": [_condition("tmdb_keyword", "xmas")]},
            ),
            False,
            ["tmdb"],
        ),
        (
            _set(
                dimension="custom",
                media_types=["movie", "show"],
                custom_values=[
                    {
                        "name": "Rocky",
                        "criteria": {
                            "movie": {"conditions": [_condition("genre", "Drama")]}
                        },
                    }
                ],
            ),
            True,
            [],
        ),
    ],
)
@pytest.mark.parametrize("said", [None, True, False])
def test_a_collection_or_set_is_smart_exactly_when_plex_tests_it_all(
    preset: dict[str, Any], smart: bool, requires: list[str], said: bool | None
) -> None:
    preset = copy.deepcopy(preset)
    (item,) = preset.get("collections") or [preset["groups"][0]["generator"]]
    if said is not None:
        item["smart"] = said
    kept, needs = _published(preset)
    (found,) = kept.get("collections") or [kept["groups"][0]["generator"]]
    assert found.get("smart", False) is smart
    assert needs == requires


def test_a_group_of_defaults_needs_nothing() -> None:
    preset = _collection(movie=_condition("genre", "Drama"))
    preset["groups"] = [{"name": "Holidays"}]
    kept, requires = _published(preset)
    assert kept["groups"] == [{"name": "Holidays"}]
    assert requires == []


@pytest.mark.parametrize(
    ("preset", "problem"),
    [
        (_preset(), "Add a collection or a set"),
        (_collection() | {"preset": None}, "Describe the preset"),
        (
            _collection(movie=_condition("genre", "Drama"))
            | {"preset": _preset()["preset"] | {"category": "music"}},
            "preset.category: Input should be",
        ),
        (
            _collection(movie=_condition("rating", 5)),
            "collections.0.criteria.movie.conditions.0.field.field: Input should be",
        ),
        (
            _collection(movie=_condition("folder", "/media")),
            "Folder names something only one install has",
        ),
        (
            _collection(movie=_condition("genre", "Drama", operator="gt")),
            "Genre cannot use the gt operator",
        ),
        (
            _collection(show=_condition("director", "Lynch")),
            "Director cannot select shows",
        ),
        (
            _collection(show=_source(type="tmdb_collection", collection_id=10)),
            "The tmdb_collection source cannot select shows",
        ),
        (
            _collection(show=_source(type="tmdb_chart", chart="upcoming")),
            "TMDB has no Coming soon chart of shows",
        ),
        (
            _set(dimension="network", media_types=["movie"]),
            "Networks cannot select movies",
        ),
        (
            _preset(
                groups=[{"name": "Decades", "request_missing": True}], collections=[]
            ),
            "groups.0.request_missing: Extra inputs are not permitted",
        ),
    ],
)
def test_a_preset_nobody_could_add_is_answered_with_why(
    preset: dict[str, Any], problem: str
) -> None:
    assert problem in str(answer(json.dumps(preset))["error"])
