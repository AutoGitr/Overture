"""What Overture's copy of the catalog contract accepts and refuses.

OvertureDB, which publishes by it, tests the contract's every rule; these
tests hold the ones Overture relies on when it reads and shares.
"""

lazy import copy
lazy from typing import Any

lazy import pytest

lazy from overture.catalog_contract.contract import (
    PRESET_VERSION,
    Identifiers,
    art_source,
    canonical_art_url,
    check_catalog_art_url,
    entry_file_stem,
    parse_entry_file_stem,
    preset_image_path,
    preset_image_url,
    preset_repo_path,
    preset_requires,
    preview_art_url,
    read_presets,
    validate_entries,
    validate_entry,
    validate_header,
    validate_preset,
)
lazy from tests.helpers.catalog_payloads import catalog_payload

TMDB = "https://image.tmdb.org/t/p/original/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg"
POSTER = "https://autogitr.github.io/OvertureDB/presets/holidays/christmas-poster.jpg"


def _preset() -> dict[str, Any]:
    """A preset with one set and one collection, as OvertureDB publishes it."""
    return {
        "preset_version": PRESET_VERSION,
        "preset": {
            "id": "holidays",
            "title": "Holidays",
            "description": "Holiday titles.",
            "category": "seasonal",
            "tags": [],
            "media_types": ["movie", "show"],
        },
        "groups": [
            {
                "name": "Decades",
                "generator": {
                    "dimension": "decade",
                    "media_types": ["movie"],
                    "smart": True,
                },
            }
        ],
        "collections": [
            {
                "title": "Christmas",
                "criteria": {
                    "movie": {"conditions": [_field("tmdb_keyword", "is", "xmas")]},
                    "show": {
                        "conditions": [_source(type="mdblist", identifiers=["a/b"])]
                    },
                },
            }
        ],
    }


def _field(field: str, operator: str, value: object) -> dict[str, object]:
    return {"kind": "field", "field": field, "operator": operator, "value": value}


def _source(**source: object) -> dict[str, object]:
    return {"kind": "source", "source": source}


def _selecting(media_type: str, condition: dict[str, object]) -> dict[str, Any]:
    preset = _preset()
    preset["collections"][0]["criteria"] = {media_type: {"conditions": [condition]}}
    return preset


def _custom_set(**generator: object) -> dict[str, Any]:
    preset = _preset()
    preset["groups"][0]["generator"] = {
        "dimension": "custom",
        "media_types": ["movie"],
        **generator,
    }
    return preset


def _with_poster(url: str) -> dict[str, Any]:
    preset = _preset()
    preset["collections"][0]["art"] = {"poster": {"url": url}}
    return preset


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://example.com/my poster.jpg", "spaces or backslashes"),
        ("https://[::1/poster.jpg", "not a valid URL"),
        ("ftp://example.com/poster.jpg", r"must be an http\(s\) URL"),
        ("https://image.tmdb.org:8443/t/p/original/a.jpg", "standard port"),
        ("https://image.tmdb.org/t/p/original/logo.svg", "must point at an image"),
    ],
)
def test_an_artwork_link_names_an_image_openly(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        canonical_art_url(url)


def test_the_catalog_holds_only_canonical_links() -> None:
    check_catalog_art_url(TMDB)
    with pytest.raises(ValueError, match="must use its canonical form"):
        check_catalog_art_url(TMDB.replace("original", "w342"))


def test_a_link_no_source_serves_smaller_has_no_preview() -> None:
    assert preview_art_url(TMDB, size="w342") == TMDB.replace("original", "w342")
    for url in ("https://example.com/poster.jpg", "https://[::1/poster.jpg"):
        assert preview_art_url(url, size="w342") is None
        assert art_source(url) is None


def test_an_entry_is_named_after_its_first_id() -> None:
    identities: list[Identifiers] = [
        {"tmdb_id": 603},
        {"tvdb_id": 81189},
        {"imdb_id": "tt0133093"},
    ]
    for identity in identities:
        assert (
            parse_entry_file_stem(entry_file_stem(identity)) == (*identity.items(),)[0]
        )
    with pytest.raises(ValueError, match="Not an entry name"):
        parse_entry_file_stem("tmdb-0")
    with pytest.raises(ValueError, match="An entry needs a TMDB"):
        entry_file_stem({"tmdb_id": None})


def test_an_entry_is_a_json_object() -> None:
    with pytest.raises(ValueError, match="object"):
        validate_entry(["tmdb-603"])


def test_an_entry_is_refused_for_what_its_schema_cannot_say() -> None:
    show, _movie = catalog_payload()["entries"]
    first = show["seasons"][1]
    twice = {**show, "seasons": [first, {**first, "poster_url": TMDB}]}
    with pytest.raises(ValueError, match="duplicate season numbers"):
        validate_entry(twice)
    with pytest.raises(ValueError, match="Duplicate catalog identity"):
        validate_entries([show, show])
    with pytest.raises(ValueError, match="Payload is not a"):
        validate_header([])
    consistent = {
        "media_type": "collection",
        "title": "Saga",
        "tmdb_id": 10,
        "poster_url_individual": None,
        "poster_url_matte": "https://assets.fanart.tv/fanart/a.jpg",
        "poster_url_overlay": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
    }
    with pytest.raises(ValueError, match=r"poster_url_matte: .*TMDB or TPDb"):
        validate_entry(consistent)


def test_a_presets_files_are_named_after_it() -> None:
    assert preset_repo_path("holidays") == "data/presets/holidays.json"
    assert preset_image_url("holidays", "christmas-poster.jpg") == POSTER
    assert preset_image_path(POSTER) == "data/presets/holidays/christmas-poster.jpg"
    assert preset_image_path(TMDB) is None


def test_a_preset_names_the_sources_it_needs() -> None:
    assert preset_requires(_preset()) == ["mdblist", "tmdb"]
    assert preset_requires({"groups": [{"name": "Holidays"}]}) == []
    assert validate_preset(
        {**_preset(), "groups": [{"name": "Holidays"}]}, published=False
    )


@pytest.mark.parametrize(
    ("preset", "message"),
    [
        (_selecting("movie", _field("folder", "is", "x")), "only one install has"),
        (_selecting("movie", _field("tmdb_keyword", "gt", "x")), "the gt operator"),
        (_selecting("show", _field("director", "is", "x")), "cannot be tested on"),
        (
            _selecting("show", _source(type="tmdb_collection", collection_id=10)),
            "cannot select shows",
        ),
        (
            _selecting("show", _source(type="tmdb_chart", chart="upcoming")),
            "TMDB has no upcoming chart of shows",
        ),
        (
            {**_preset(), "collections": _preset()["collections"] * 2},
            "give each its own title",
        ),
        (_custom_set(dimension="network"), "network sets cannot hold movies"),
        (
            _custom_set(
                custom_values=[
                    {
                        "name": "Rocky",
                        "criteria": {
                            kind: {"conditions": [_field("title", "is", "Rocky")]}
                            for kind in ("movie", "show")
                        },
                    }
                ]
            ),
            "the set holds no shows",
        ),
        (
            _custom_set(
                dimension="decade",
                smart=False,
                criteria={"conditions": [_field("folder", "is", "x")]},
            ),
            r"groups\.0\.generator\.criteria: folder",
        ),
        (
            _custom_set(
                custom_values=[
                    {
                        "name": "Rocky",
                        "criteria": {
                            "movie": {"conditions": [_field("folder", "is", "x")]}
                        },
                    }
                ]
            ),
            r"custom_values\.0\.criteria\.movie: folder",
        ),
    ],
)
def test_a_preset_is_refused_for_what_overture_could_not_add(
    preset: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_preset(preset, published=False)


def test_a_published_preset_describes_itself_and_links_its_own_art(
    subtests: pytest.Subtests,
) -> None:
    assert validate_preset(_with_poster(POSTER), published=True)
    movies_only = copy.deepcopy(_preset())
    movies_only["preset"]["media_types"] = ["movie"]
    mislabelled = copy.deepcopy(_preset())
    mislabelled["groups"][0]["generator"]["smart"] = False
    for message, preset in {
        "describe the preset": {
            key: value for key, value in _preset().items() if key != "preset"
        },
        "add show": movies_only,
        "set it to true": mislabelled,
        "must point at an image": _with_poster(
            "https://image.tmdb.org/t/p/original/logo.svg"
        ),
        "artwork must come from": _with_poster("https://example.com/poster.jpg"),
        "canonical form": _with_poster(TMDB.replace("original", "w342")),
        "link the preset's own images": _with_poster(
            POSTER.replace("holidays", "other")
        ),
    }.items():
        with subtests.test(message), pytest.raises(ValueError, match=message):
            validate_preset(preset, published=True)


@pytest.mark.parametrize(
    ("bundle", "message"),
    [
        (b"[]", "not an OvertureDB presets bundle"),
        (b'{"presets": {}}', "no presets list"),
        (b'{"presets": []}', "header is incomplete"),
    ],
)
def test_a_presets_bundle_has_a_header_and_a_list(bundle: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read_presets(bundle)


def test_a_custom_value_may_select_for_one_of_its_sets_media_types() -> None:
    criteria = {"conditions": [_field("tmdb_keyword", "is", "xmas")]}
    preset = _custom_set(
        media_types=["movie", "show"],
        custom_values=[{"name": "Christmas", "criteria": {"movie": criteria}}],
    )
    validate_preset(preset, published=False)

    preset["groups"][0]["generator"]["media_types"] = ["show"]
    with pytest.raises(ValueError, match=r"custom_values\.0"):
        validate_preset(preset, published=False)
