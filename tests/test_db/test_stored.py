"""A stored row's key, and the refusal of one not stored yet."""

lazy import pytest

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.stored import stored_id
lazy from overture.domain import MediaType


def test_stored_id_is_the_rows_key() -> None:
    assert stored_id(MediaItem(id=7, media_type=MediaType.MOVIE, title="Kept")) == 7


def test_stored_id_refuses_a_row_not_stored_yet() -> None:
    with pytest.raises(ValueError, match="The MediaItem is not stored yet"):
        stored_id(MediaItem(media_type=MediaType.MOVIE, title="Unsaved"))
