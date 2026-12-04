"""Managed job lifecycle and snapshot ownership."""

lazy import asyncio
lazy from datetime import datetime

lazy from overture.domain import JobKind
lazy from overture.jobs.kinds import LifecycleStatus
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.runner import JobContext
lazy from overture.jobs.slot import JobSnapshot, ManagedBackgroundJob
lazy from tests.publishers import NullEventPublisher
lazy from tests.runtime_helpers import (
    EARLIER,
    FINISHED,
    RecordingPublisher,
    job_event,
    scan_issue,
)

SCAN_LIFECYCLE = ManagedJobLifecycle(JobKind.ASSET_SCAN)


class TestBackgroundJobState:
    def test_terminal_snapshots_clear_and_patch_only_when_tokens_match(self) -> None:
        slot = ManagedBackgroundJob(SCAN_LIFECYCLE, NullEventPublisher())
        issue = scan_issue("/media/Alien/folder.jpg", "/media/Alien/poster.jpg")
        slot.save_snapshot(
            "assets.scan.completed",
            job_event(
                "assets.scan.completed", {"finished_at": FINISHED, "issues": [issue]}
            ),
        )

        assert slot.clear_final_snapshot(EARLIER) == "stale"
        patched = slot.patch_final_snapshot(
            FINISHED,
            lambda payload: {**payload, "issues": [{**issue, "renamed": True}]},
        )
        assert patched is not None
        event, payload = patched
        assert event == "assets.scan.completed"
        assert payload.model_dump(mode="json")["issues"] == [{**issue, "renamed": True}]
        assert slot.clear_final_snapshot(FINISHED) == "cleared"
        assert slot.clear_final_snapshot(FINISHED) == "empty"

    async def test_slot_tracks_running_state_stop_requests_and_snapshots(self) -> None:
        slot = ManagedBackgroundJob(SCAN_LIFECYCLE, NullEventPublisher())
        event = asyncio.Event()

        async def job():
            await event.wait()

        assert slot.start_with_context(lambda _: job()) is True
        assert slot.start_with_context(lambda _: job()) is False
        assert slot.running is True

        slot.request_stop()
        completed = job_event("assets.scan.completed", {"finished_at": FINISHED})
        slot.save_snapshot("assets.scan.completed", completed)
        assert slot.stop_requested is True
        assert slot.final_snapshot == JobSnapshot("assets.scan.completed", completed)

        event.set()
        await slot.wait_idle()
        assert slot.running is False

    async def test_cancelled_task_is_cleared_without_raising(self) -> None:
        slot = ManagedBackgroundJob(SCAN_LIFECYCLE, NullEventPublisher())

        async def job():
            await asyncio.Event().wait()

        assert slot.start_with_context(lambda _: job()) is True
        task = slot.task
        assert task is not None
        task.cancel()
        await slot.wait_idle()

        assert slot.running is False
        assert slot.task is None

    async def test_registry_stop_drains_active_jobs_and_terminal_events(self) -> None:
        publisher = RecordingPublisher()
        registry = BackgroundJobRegistry(publisher)

        async def job() -> None:
            await asyncio.Event().wait()

        assert registry.art_match.start_with_context(lambda _: job()) is True
        await asyncio.sleep(0)
        await registry.stop()

        assert registry.art_match.running is False
        assert registry.art_match.task is None
        assert publisher.events[0][0] == "match.stopped"

    async def test_slot_context_publishes_standard_lifecycle_payload(
        self,
    ) -> None:
        publisher = RecordingPublisher()
        slot = ManagedBackgroundJob(
            ManagedJobLifecycle(
                JobKind.SYNC,
                event_job_id="sync:manual",
                target={"library_ids": ["1:1"]},
            ),
            publisher=publisher,
        )

        async def job(context: JobContext) -> None:
            await context.publish_lifecycle(LifecycleStatus.PROGRESS, done=1, total=2)

        assert slot.start_with_context(job) is True
        await slot.wait_idle()
        assert [event for event, _ in publisher.events] == [
            "sync.progress",
            "sync.completed",
        ]
        progress = publisher.events[0][1]
        assert progress["job"] == {
            "kind": "sync",
            "status": "progress",
            "id": "sync:manual",
            "target": {"library_ids": ["1:1"]},
            "error": None,
        }
        started_at = datetime.fromisoformat(progress["started_at"])
        assert (progress["done"], progress["total"], started_at) == (
            1,
            2,
            slot.started_at,
        )

    def test_registry_keeps_terminal_snapshots_independent(self) -> None:
        registry = BackgroundJobRegistry(NullEventPublisher())
        completed = job_event("assets.scan.completed", {"issues": []})
        registry.asset_scan.save_snapshot("assets.scan.completed", completed)
        assert registry.asset_scan.final_snapshot == JobSnapshot(
            "assets.scan.completed", completed
        )
        assert all(
            slot.final_snapshot is None
            for slot in registry.values()
            if slot is not registry.asset_scan
        )
