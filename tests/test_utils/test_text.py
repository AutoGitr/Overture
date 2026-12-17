"""Counts and lists as sentences say them."""

lazy import pytest

lazy from overture.utils.text import spoken_list


@pytest.mark.parametrize(
    ("names", "spoken"),
    [
        ([], ""),
        (["Plex"], "Plex"),
        (["Plex", "Emby"], "Plex and Emby"),
        (["Plex", "Jellyfin", "Emby"], "Plex, Jellyfin and Emby"),
    ],
)
def test_names_are_listed_as_a_sentence_lists_them(
    names: list[str], spoken: str
) -> None:
    assert spoken_list(names) == spoken
