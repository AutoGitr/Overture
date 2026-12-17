"""What a collection's sync says it did on each server."""

lazy import pytest

lazy from overture.domain import JobOutcome
lazy from overture.schemas.job_log import LogServer
lazy from overture.services.collections.sync_outcome import CopyChange, SyncOutcome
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


async def test_a_failure_joins_the_entry_of_the_copy_it_happened_to() -> None:
    outcome = SyncOutcome(
        changes=[CopyChange(1, ("1:a",), added=1, held=1)],
        held_back="left as it is",
    )

    outcome.record(
        [
            CopyChange(1, ("1:a",), error="refused"),
            CopyChange(1, ("1:a",), error="refused again"),
            CopyChange(2, ("2:a",), error="unreachable"),
        ]
    )

    assert outcome.errors == "refused; unreachable"
    report = RecordedReport()
    await outcome.report(report, "Saga", lambda server_id: LogServer(server_id, "Plex"))
    assert (report[JobOutcome.ERROR], report[JobOutcome.SKIPPED]) == (2, 1)
