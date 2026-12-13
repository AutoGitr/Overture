"""What happens to a failure where a run, or one step of it, ends.

An expected failure is shown by its message. Any other is a defect: its
message may say anything, so it goes to the log with its traceback, and what
is shown only points there.
"""

lazy import logging
lazy import sqlite3
lazy from collections.abc import Awaitable
lazy from dataclasses import dataclass

lazy from sqlalchemy.exc import SQLAlchemyError

lazy from overture.utils.errors import OvertureError

logger = logging.getLogger(__name__)

#: What work can fail with through no defect: a failure Overture describes
#: itself, or one of the database or the disk. Errors of any other library
#: are translated to the first where the library is called.
EXPECTED_ERRORS = (OvertureError, SQLAlchemyError, sqlite3.Error, OSError)

#: The reason shown for a defect.
UNEXPECTED_FAILURE = "unexpected error; see Overture's log"


def failure_reason(exc: BaseException) -> str:
    """What to show for *exc*; a defect's own message never is."""
    if isinstance(exc, EXPECTED_ERRORS):
        return str(exc) or type(exc).__name__
    return UNEXPECTED_FAILURE


@dataclass(frozen=True, slots=True)
class Failure:
    """Why one step of a run failed, as it is shown."""

    reason: str


async def attempt[T](what: str, work: Awaitable[T]) -> T | Failure:
    """Await *work*, one step of a run, so its failure never ends the run.

    *what* names the step in the log. Cancellation still goes through.
    """
    try:
        return await work
    except EXPECTED_ERRORS as exc:
        # The run's own log shows the reason; the traceback is detail.
        logger.debug("%s failed", what, exc_info=exc)
        return Failure(failure_reason(exc))
    except Exception:
        logger.exception("%s failed", what)
        return Failure(UNEXPECTED_FAILURE)
