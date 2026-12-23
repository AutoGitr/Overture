"""Managed job lifecycle and snapshot ownership."""

lazy import asyncio
lazy from datetime import datetime

lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.runner import JobContext
lazy from overture.jobs.slot import JobSnapshot, ManagedBackgroundJob
lazy from overture.utils.time import utc_now
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    EARLIER,
    FINISHED,
    RecordingPublisher,
    job_event,
)


class TestBackgroundJobState:
    def test_terminal_snapshots_clear_only_when_tokens_match(
        self, database: Database
    ) -> None:
        slot = ManagedBackgroundJob(
            JobKind.RENAMER, NullEventPublisher(), database=database
        )
        slot.remember(
            "renamer.completed",
            job_event("renamer.completed", {"finished_at": FINISHED}),
        )

        assert slot.clear_final_snapshot(EARLIER) == "stale"
        assert slot.clear_final_snapshot(FINISHED) == "cleared"
        assert slot.clear_final_snapshot(FINISHED) == "empty"

    async def test_slot_tracks_running_state_stop_requests_and_snapshots(
        self, database: Database
    ) -> None:
        slot = ManagedBackgroundJob(
            JobKind.RENAMER, NullEventPublisher(), database=database
        )
        event = asyncio.Event()

        async def job() -> None:
            await event.wait()

        assert slot.start_with_context(lambda _: job())
        assert slot.start_with_context(lambda _: job()) is None
        assert slot.running is True

        assert slot.request_stop() is True
        completed = job_event("renamer.completed", {"finished_at": FINISHED})
        slot.remember("renamer.completed", completed)
        assert slot.final_snapshot == JobSnapshot("renamer.completed", completed)

        event.set()
        await slot.wait_idle()
        assert slot.running is False

    async def test_cancelled_task_is_cleared_without_raising(
        self, database: Database
    ) -> None:
        slot = ManagedBackgroundJob(
            JobKind.RENAMER, NullEventPublisher(), database=database
        )

        async def job() -> None:
            await asyncio.Event().wait()

        assert slot.start_with_context(lambda _: job())
        task = slot.task
        assert task is not None
        task.cancel()
        await slot.wait_idle()

        assert slot.running is False
        assert slot.task is None

    async def test_registry_stop_drains_active_jobs_and_terminal_events(
        self, database: Database
    ) -> None:
        publisher = RecordingPublisher()
        registry = BackgroundJobRegistry(publisher, database=database)

        async def job() -> None:
            await asyncio.Event().wait()

        assert registry.art_match.start_with_context(lambda _: job())
        await asyncio.sleep(0)
        await registry.stop()

        assert registry.art_match.running is False
        assert registry.art_match.task is None
        assert publisher.events[0][0] == "assets.art.stopped"

    async def test_slot_context_publishes_standard_lifecycle_payload(
        self,
        database: Database,
    ) -> None:
        publisher = RecordingPublisher()
        slot = ManagedBackgroundJob(JobKind.SYNC, publisher, database=database)

        async def job(context: JobContext) -> None:
            await context.publish_lifecycle(
                LifecycleStatus.PROGRESS, {"done": 1, "total": 2}
            )

        assert slot.start_with_context(job)
        await slot.wait_idle()
        assert [event for event, _ in publisher.events] == [
            "sync.progress",
            "sync.completed",
        ]
        progress = publisher.events[0][1]
        assert progress["job"] == {
            "kind": "sync",
            "status": "progress",
            "error": None,
        }
        assert (progress["done"], progress["total"]) == (1, 2)
        assert datetime.fromisoformat(progress["started_at"]) <= utc_now()

    def test_registry_keeps_terminal_snapshots_independent(
        self, database: Database
    ) -> None:
        registry = BackgroundJobRegistry(NullEventPublisher(), database=database)
        completed = job_event("renamer.completed", {})
        registry.renamer.remember("renamer.completed", completed)
        assert registry.renamer.final_snapshot == JobSnapshot(
            "renamer.completed", completed
        )
        assert all(
            slot.final_snapshot is None
            for slot in registry.values()
            if slot is not registry.renamer
        )
