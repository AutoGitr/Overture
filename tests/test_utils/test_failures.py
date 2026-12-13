"""One failed step of a run is shown by its reason, and a defect only logged."""

lazy import asyncio
lazy import logging
lazy from typing import Never

lazy import pytest
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.failures import UNEXPECTED_FAILURE, Failure, attempt


async def _fail(error: BaseException) -> Never:
    raise error


async def test_a_step_that_succeeds_gives_its_result() -> None:
    assert await attempt("A step", asyncio.sleep(0, "done")) == "done"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (UpstreamError("TMDB returned HTTP 500"), "TMDB returned HTTP 500"),
        (SQLAlchemyError("database is locked"), "database is locked"),
        (PermissionError("read-only folder"), "read-only folder"),
        (TimeoutError(), "TimeoutError"),
    ],
)
async def test_an_expected_failure_is_shown_by_its_message(
    caplog: pytest.LogCaptureFixture, error: Exception, reason: str
) -> None:
    assert await attempt("A step", _fail(error)) == Failure(reason)
    assert [record for record in caplog.records if record.levelno > logging.DEBUG] == []


async def test_a_defect_is_logged_with_its_traceback_and_never_shown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    defect = KeyError("token=secret")

    assert await attempt("A step", _fail(defect)) == Failure(UNEXPECTED_FAILURE)

    [record] = caplog.records
    assert record.getMessage() == "A step failed"
    assert record.exc_info is not None
    assert record.exc_info[1] is defect


async def test_cancellation_goes_through() -> None:
    with pytest.raises(asyncio.CancelledError):
        await attempt("A step", _fail(asyncio.CancelledError()))
