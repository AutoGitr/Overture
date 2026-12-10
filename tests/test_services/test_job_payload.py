"""Public job metadata and error redaction."""

lazy from overture.domain import JobKind
lazy from overture.jobs.kinds import LifecycleStatus
lazy from overture.jobs.lifecycle import build_job_payload


class TestJobPayload:
    def test_build_job_payload_places_metadata_in_stable_job_envelope(self) -> None:
        payload = build_job_payload(
            JobKind.ASSETS_ART,
            LifecycleStatus.PROGRESS,
            event_job_id="job-1",
            target={"item_id": 7},
            done=1,
            total=10,
        )

        assert payload["done"] == 1
        assert payload["total"] == 10
        assert payload["job"] == {
            "kind": "assets_art",
            "status": "progress",
            "id": "job-1",
            "target": {"item_id": 7},
        }

    def test_build_job_payload_adds_typed_error_metadata(self) -> None:
        payload = build_job_payload(
            JobKind.ASSETS_ART,
            LifecycleStatus.FAILED,
            error="failed with token=secret",
        )

        assert payload["job"] == {
            "kind": "assets_art",
            "status": "failed",
            "error": {"message": "failed with token=secret"},
        }
