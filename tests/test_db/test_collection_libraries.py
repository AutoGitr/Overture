"""A collection's library, and the copy its server holds."""

lazy import pytest

lazy from overture.db.models.media_collection import CollectionLibrary
lazy from overture.domain import MediaType


def test_a_library_waiting_for_its_copy_has_no_id_to_give() -> None:
    part = CollectionLibrary(
        library_id="1:movies", media_type=MediaType.MOVIE, server_id=1
    )

    with pytest.raises(ValueError, match="no server collection yet"):
        _ = part.copy_id
