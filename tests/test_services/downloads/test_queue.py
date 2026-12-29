"""What the download queue does with downloads, before any worker takes one."""

lazy import asyncio
lazy import logging
lazy from typing import Any

lazy import pytest

lazy from overture.db.session import Database
lazy from overture.domain import DownloadStatus, JobOutcome, ServerAsset
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.services.downloads.queue import (
    Download,
    DownloadQueue,
    Ending,
    JobTarget,
)
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.waiting import waited_on
lazy from tests.helpers.runtime_helpers import RecordingPublisher, queued_targets
lazy from tests.helpers.waits import HANG_GUARD

CANCELLED = Ending(JobOutcome.SKIPPED, "download cancelled")

POSTER = JobTarget(ServerAsset.POSTER, "https://images.test/a.jpg", media_item_id=1)
OTHER = JobTarget(ServerAsset.POSTER, "https://images.test/b.jpg", media_item_id=1)
BACKGROUND = JobTarget(ServerAsset.BACKGROUND, "upload", media_item_id=1, uploaded=True)
SEASON_1 = JobTarget(
    ServerAsset.SEASON_POSTER, "https://images.test/1.jpg", media_item_id=1, season_id=1
)
SEASON_2 = JobTarget(
    ServerAsset.SEASON_POSTER, "https://images.test/2.jpg", media_item_id=1, season_id=2
)
THEME = JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1)
SAGA_THEME = JobTarget(ServerAsset.THEME, "abcDEF123_4", collection_id=1)


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def queue(publisher: RecordingPublisher) -> DownloadQueue:
    return DownloadQueue(publisher=publisher)


async def _add(
    queue: DownloadQueue, database: Database, *targets: JobTarget
) -> list[Download]:
    async with database.write_session() as session:
        return [
            queue.queue_job(session, target, "Alien").download for target in targets
        ]


async def test_a_download_is_queued_as_its_transaction_commits(
    queue: DownloadQueue, database: Database
) -> None:
    async with database.write_session() as session:
        queued = queue.queue_job(session, POSTER, "Alien")
        assert queue.active == []

    assert queued.created
    assert queue.active == [queued.download]


async def test_a_transaction_that_fails_changes_nothing(
    queue: DownloadQueue, publisher: RecordingPublisher, database: Database
) -> None:
    [waiting] = await _add(queue, database, POSTER)

    async def fail() -> None:
        async with database.write_session() as session:
            queue.queue_job(session, OTHER, "Alien")
            queue.cancel(session, lambda _target: True)
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        await fail()

    assert queue.active == [waiting]
    assert publisher.events == []


async def test_an_asset_has_one_download_the_newest_choice(
    queue: DownloadQueue, publisher: RecordingPublisher, database: Database
) -> None:
    first, season, theme = await _add(queue, database, POSTER, SEASON_2, SAGA_THEME)

    async with database.write_session() as session:
        same = queue.queue_job(session, POSTER, "Alien")
        filled = queue.queue_job(session, OTHER, "Alien", supersede=False)
        newer = queue.queue_job(session, OTHER, "Alien")
        queue.queue_job(session, SEASON_1, "Alien")

    assert (same.download, same.created) == (first, False)
    assert (filled.download, filled.created) == (first, False)
    assert first.ended.result() == CANCELLED
    assert not season.ended.done()
    assert not theme.ended.done()
    assert newer.download in queue.active
    assert queued_targets(queue) == [SEASON_2, SAGA_THEME, OTHER, SEASON_1]
    [cancelled] = publisher.payloads("download.cancelled")
    assert cancelled["id"] == first.id


async def test_cancelling_ends_only_what_it_covers(
    queue: DownloadQueue, publisher: RecordingPublisher, database: Database
) -> None:
    poster, season, theme = await _add(queue, database, POSTER, SEASON_1, THEME)

    async with database.write_session() as session:
        queue.cancel(session, lambda target: target.asset is not ServerAsset.THEME)
        assert not poster.ended.done()

    assert (poster.ended.result(), season.ended.result()) == (CANCELLED, CANCELLED)
    assert queue.active == [theme]
    assert publisher.names() == ["download.cancelled"] * 2


async def test_what_someone_waits_on_goes_first_and_themes_line_up_apart(
    queue: DownloadQueue, database: Database
) -> None:
    [theme, poster, season] = await _add(queue, database, THEME, POSTER, SEASON_1)
    with waited_on():
        [chosen] = await _add(queue, database, BACKGROUND)
    async with database.write_session() as session:
        queue.cancel(session, lambda target: target == POSTER)

    async with asyncio.timeout(HANG_GUARD):
        assert await queue.next(themes=False) is chosen
        assert await queue.next(themes=False) is season
        assert await queue.next(themes=True) is theme
    assert poster.ended.done()


async def test_a_closed_queue_ends_its_downloads_and_takes_no_more(
    queue: DownloadQueue, publisher: RecordingPublisher, database: Database
) -> None:
    [waiting] = await _add(queue, database, POSTER)
    async with database.write_session() as session:
        committing = queue.queue_job(session, THEME, "Alien").download
        await queue.close()

    assert (waiting.ended.result(), committing.ended.result()) == (CANCELLED, CANCELLED)
    assert queue.active == []
    assert [
        payload["error"] for payload in publisher.payloads("download.cancelled")
    ] == [INTERRUPTED_MESSAGE] * 2
    async with database.write_session() as session:
        with pytest.raises(ConflictError, match="Downloads are stopping"):
            queue.queue_job(session, POSTER, "Alien")


async def test_a_new_connection_is_sent_each_downloads_last_event(
    queue: DownloadQueue, publisher: RecordingPublisher, database: Database
) -> None:
    [poster, theme] = await _add(queue, database, POSTER, THEME)
    queue.report(poster, DownloadStatus.PROGRESS, percent=40, stage="downloading")

    assert [
        (download.event.status, download.event.percent) for download in queue.active
    ] == [(DownloadStatus.PROGRESS, 40), (DownloadStatus.PENDING, None)]
    assert publisher.payloads("download.progress") == [
        poster.event.model_dump(mode="json")
    ]
    assert theme.event.target.model_dump() == {
        "asset": "theme",
        "media_item_id": 1,
        "season_id": None,
        "collection_id": None,
        "title": "Alien",
        "source": "YouTube",
    }


@pytest.mark.parametrize(
    ("target", "source"),
    [
        (BACKGROUND, "Upload"),
        (POSTER, "images"),
        (
            JobTarget(ServerAsset.POSTER, "https://image.tmdb.org/t/p/original/a.jpg"),
            "TMDB",
        ),
    ],
    ids=["upload", "other site", "art source"],
)
async def test_events_name_where_a_download_comes_from(
    target: JobTarget, source: str
) -> None:
    assert target.source_label == source


@pytest.mark.parametrize(
    ("target", "status", "fields", "level", "line"),
    [
        (
            POSTER,
            DownloadStatus.COMPLETED,
            {},
            logging.INFO,
            "Downloaded Alien (poster) - written to disk",
        ),
        (
            POSTER,
            DownloadStatus.COMPLETED,
            {"unchanged": True},
            logging.DEBUG,
            (
                "Downloaded Alien (poster) - download is identical to the local file; "
                "kept on disk"
            ),
        ),
        (
            SAGA_THEME,
            DownloadStatus.COMPLETED,
            {},
            logging.INFO,
            "Downloaded Alien (collection theme) - uploaded to the media server",
        ),
        (
            POSTER,
            DownloadStatus.FAILED,
            {"error": "disk full"},
            logging.WARNING,
            "Error Alien (poster) - download failed: disk full",
        ),
        (
            POSTER,
            DownloadStatus.CANCELLED,
            {},
            logging.INFO,
            "Skipped Alien (poster) - download cancelled",
        ),
    ],
    ids=["written", "unchanged", "uploaded", "failed", "cancelled"],
)
async def test_a_download_ends_once_and_logs_how(
    queue: DownloadQueue,
    publisher: RecordingPublisher,
    database: Database,
    caplog: pytest.LogCaptureFixture,
    target: JobTarget,
    status: DownloadStatus,
    fields: dict[str, Any],
    level: int,
    line: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    [download] = await _add(queue, database, target)

    queue.end(download, status, **fields)
    queue.end(download, DownloadStatus.FAILED, error="too late")

    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == "overture.services.downloads.queue"
    ] == [(level, f"Download: {line}")]
    assert publisher.names() == [f"download.{status}"]
    assert line.endswith(download.ended.result().reason)
    assert queue.active == []
