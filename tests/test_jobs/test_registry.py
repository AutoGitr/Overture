"""One library operation at a time, and schedules that wait for their turn."""

lazy import asyncio

lazy import pytest

lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.runner import JobBody, ManagedJob
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.errors import ConflictError
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import finish_run
lazy from tests.helpers.waits import HANG_GUARD


@pytest.fixture
def jobs(database: Database) -> Jobs:
    return Jobs(NullEventPublisher(), database=database)


def _held(release: asyncio.Event) -> JobBody:
    async def body(_job: ManagedJob) -> None:
        await release.wait()

    return body


async def _nothing(_job: ManagedJob) -> None:
    return None


async def test_one_operation_runs_at_a_time_in_all_its_jobs(jobs: Jobs) -> None:
    release = asyncio.Event()

    assert jobs.start(JobKind.ASSETS_ART, _held(release))
    assert jobs.start(JobKind.ASSETS_THEMES, _held(release))
    assert jobs.start(JobKind.ASSETS_ART, _held(release)) is False
    for kind in (JobKind.RENAMER, JobKind.AUDIT, JobKind.AUDIT_FIX, JobKind.SYNC):
        with pytest.raises(ConflictError) as blocked:
            jobs.start(kind, _held(release))
        assert str(blocked.value) == (
            "Wait for Assets art run, Assets theme run to finish"
        )
        assert jobs[kind].running is False
    # Neither reads nor writes the library's titles.
    assert jobs.start(JobKind.BACKUP, _held(release))
    assert jobs.start(JobKind.CATALOG_SYNC, _held(release))

    release.set()
    for slot in jobs:
        await slot.wait_idle()
    assert jobs.start(JobKind.SYNC, _nothing)
    with pytest.raises(ConflictError, match="Wait for library sync to finish"):
        jobs.start(JobKind.RENAMER, _nothing)
    await jobs.stop()


async def _run(
    jobs: Jobs, kind: JobKind, body: JobBody, reports: list[str | None]
) -> JobEvent | None:
    return await asyncio.wait_for(
        jobs.run(kind, body, schedule="Nightly", report=reports.append),
        timeout=HANG_GUARD,
    )


@pytest.mark.parametrize("in_the_way", [JobKind.RENAMER, JobKind.SYNC])
async def test_a_scheduled_run_waits_and_says_what_for(
    in_the_way: JobKind, jobs: Jobs
) -> None:
    release = asyncio.Event()
    reports: list[str | None] = []
    ran: list[str | None] = []

    async def sync(job: ManagedJob) -> None:
        ran.append(job.schedule)

    assert jobs.start(in_the_way, _held(release))
    waiting = asyncio.create_task(_run(jobs, JobKind.SYNC, sync, reports))
    await asyncio.sleep(0.01)
    assert (reports, ran) == ([jobs[in_the_way].name], [])

    release.set()
    ended = await waiting

    assert ended is not None
    assert ended.status is LifecycleStatus.COMPLETED
    assert ended.schedule == "Nightly"
    assert reports == [jobs[in_the_way].name, None]
    assert ran == ["Nightly"]


async def test_only_a_run_started_by_hand_keeps_its_result(jobs: Jobs) -> None:
    await _run(jobs, JobKind.SYNC, _nothing, [])
    assert jobs[JobKind.SYNC].final is None

    assert jobs.start(JobKind.SYNC, _nothing)
    await jobs[JobKind.SYNC].wait_idle()
    assert jobs[JobKind.SYNC].final is not None


async def test_a_scheduled_run_stopped_before_it_began_has_no_result(
    jobs: Jobs,
) -> None:
    def stop(waits_for: str | None) -> None:
        assert waits_for is None
        assert jobs[JobKind.SYNC].stop()

    assert (
        await asyncio.wait_for(
            jobs.run(JobKind.SYNC, _nothing, schedule=None, report=stop),
            timeout=HANG_GUARD,
        )
        is None
    )


async def test_a_schedule_that_gives_up_waiting_starts_nothing(jobs: Jobs) -> None:
    release = asyncio.Event()
    assert jobs.start(JobKind.RENAMER, _held(release))
    waiting = asyncio.create_task(_run(jobs, JobKind.SYNC, _nothing, []))
    await asyncio.sleep(0)

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    release.set()
    await jobs[JobKind.RENAMER].wait_idle()

    assert jobs[JobKind.SYNC].task is None


async def test_the_last_results_of_a_process_show_in_the_next(
    jobs: Jobs, database: Database
) -> None:
    await finish_run(jobs[JobKind.RENAMER], database)
    after = Jobs(NullEventPublisher(), database=database)

    await after.resume()

    assert {slot.kind: slot.final for slot in after if slot.final} == {
        JobKind.RENAMER: jobs[JobKind.RENAMER].final
    }


async def test_stopping_ends_every_job(jobs: Jobs) -> None:
    kinds = (JobKind.ASSETS_ART, JobKind.BACKUP)
    for kind in kinds:
        assert jobs.start(kind, _held(asyncio.Event()))
    await asyncio.sleep(0)

    await jobs.stop()

    assert [jobs[kind].running for kind in kinds] == [False, False]
    assert {
        slot.kind: slot.final.status for slot in jobs if slot.final
    } == dict.fromkeys(kinds, LifecycleStatus.STOPPED)
