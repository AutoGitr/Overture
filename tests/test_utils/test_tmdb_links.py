"""TMDB IDs as people type or paste them."""

lazy import pytest
lazy from hypothesis import given
lazy from hypothesis import strategies as st

lazy from overture.utils.tmdb_links import tmdb_page_id


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (" 8136 ", 8136),
        ("https://www.themoviedb.org/list/8136-best-of", 8136),
        ("https://www.themoviedb.org/person/31-tom-hanks?language=en", 31),
        ("https://www.themoviedb.org/company/41077/movie", 41077),
        ("https://www.themoviedb.org/de-DE/keyword/10051-heist", 10051),
        ("https://example.com/list/8136", None),
        ("Tom Hanks", None),
        ("0", None),
        ("²", None),
    ],
)
def test_an_id_is_read_from_a_number_or_a_tmdb_page_link(
    text: str, expected: int | None
) -> None:
    assert tmdb_page_id(text) == expected


_KINDS = st.sampled_from(
    ["person", "company", "keyword", "list", "collection", "movie", "tv"]
)
_LANGUAGES = st.sampled_from(["", "de/", "pt-BR/"])
_SLUGS = st.from_regex(r"(-[a-z0-9-]*)?(/[a-z]+)?(\?[a-z=&]*)?", fullmatch=True)


@given(st.integers(1, 10**15), _KINDS, _LANGUAGES, _SLUGS)
def test_any_id_reads_back_from_its_number_and_its_page_link(
    tmdb_id: int, kind: str, language: str, slug: str
) -> None:
    link = f"https://www.themoviedb.org/{language}{kind}/{tmdb_id}{slug}"

    assert tmdb_page_id(f" {tmdb_id} ") == tmdb_id
    assert tmdb_page_id(link) == tmdb_id


@given(st.text())
def test_any_text_reads_as_a_positive_id_or_none(text: str) -> None:
    found = tmdb_page_id(text)

    assert found is None or found > 0
