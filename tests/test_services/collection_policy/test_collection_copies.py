"""Which server copy stands for a collection held on several servers."""

lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.services.collection_policy.copies import lead_copy
lazy from tests.helpers.collection_helpers import server_copy


def _held(*copies: tuple[int, str | None]) -> MediaCollection:
    """A collection with a copy on each server, in the order they were made."""
    return MediaCollection(
        title="Saga",
        copies=[
            server_copy(f"{server_id}:movies", server_item_id)
            for server_id, server_item_id in copies
        ],
    )


def test_the_copy_on_the_earliest_configured_server_leads() -> None:
    row = _held((2, "jellyfin-saga"), (1, "plex-saga"))

    lead = lead_copy(row, [1, 2])

    assert lead is not None
    assert (lead.server_id, lead.server_item_id) == (1, "plex-saga")
    assert lead_copy(row, [2, 1]) is row.copies[0]


def test_copies_on_servers_no_longer_configured_or_not_made_never_lead() -> None:
    row = _held((3, "gone-saga"), (1, None), (2, "jellyfin-saga"))

    lead = lead_copy(row, [1, 2])

    assert lead is not None
    assert lead.server_item_id == "jellyfin-saga"
    assert lead_copy(row, [1]) is None
