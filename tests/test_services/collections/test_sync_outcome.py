"""What a collection's sync says it did on each server."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import JobOutcome
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.services.collections.sync_outcome import CopyChange, SyncOutcome
lazy from tests.helpers.collection_fakes import JellyfinProvider, Provider, TwoServers
lazy from tests.helpers.collection_helpers import server_copy
lazy from tests.helpers.sync_helpers import RecordedReport


@pytest.mark.parametrize(
    ("change", "outcome", "reason"),
    [
        (
            CopyChange(1, ("1:a",), added=2, removed=1, held=1),
            JobOutcome.UPDATED,
            "2 added and 1 removed in Movies, leaving 1 title",
        ),
        (
            CopyChange(1, ("1:a",), held=3),
            JobOutcome.UNCHANGED,
            "holds the same 3 titles in Movies",
        ),
    ],
)
def test_a_copys_entry_says_what_changed(
    change: CopyChange, outcome: JobOutcome, reason: str
) -> None:
    assert change.entry("Movies") == (outcome, reason)


async def test_a_failure_joins_the_entry_of_the_copy_it_happened_to(
    app_config: Settings,
) -> None:
    outcome = SyncOutcome(
        changes=[CopyChange(1, ("1:a",), added=1, held=1)],
        held_back="left as it is",
    )

    for library_id, why in (
        ("1:a", "refused"),
        ("1:a", "refused again"),
        ("2:a", "unreachable"),
    ):
        outcome.failed(server_copy(library_id), MediaServerError(why))

    assert outcome.errors == "refused; unreachable"
    report = RecordedReport()
    servers = TwoServers(app_config, Provider(app_config), JellyfinProvider(app_config))
    await outcome.report(report, "Saga", servers)
    assert (report[JobOutcome.ERROR], report[JobOutcome.SKIPPED]) == (2, 1)
