"""How a failure is answered: the one place a kind of error gets an HTTP status."""

lazy from collections.abc import Mapping
lazy from http import HTTPStatus
lazy from typing import Any, cast

lazy from fastapi import FastAPI, Request
lazy from fastapi.exceptions import RequestValidationError
lazy from fastapi.responses import JSONResponse
lazy from starlette.exceptions import HTTPException as StarletteHTTPException

lazy from overture.schemas.common import (
    ErrorResponse,
    ValidationErrorResponse,
    ValidationIssue,
)
lazy from overture.utils.errors import (
    ConflictError,
    ForbiddenError,
    InvalidRequestError,
    NotFoundError,
    NotSignedInError,
    OvertureError,
    TooManyAttemptsError,
    UnavailableError,
    UnsupportedMediaError,
    UpstreamError,
)
lazy from overture.utils.request_logging import note_failure

#: The status each kind of failure is answered with. A subclass answers as the
#: nearest kind it has, and a failure of no kind is one of Overture's own.
STATUSES: Mapping[type[OvertureError], HTTPStatus] = frozendict(
    {
        InvalidRequestError: HTTPStatus.UNPROCESSABLE_CONTENT,
        NotSignedInError: HTTPStatus.UNAUTHORIZED,
        ForbiddenError: HTTPStatus.FORBIDDEN,
        NotFoundError: HTTPStatus.NOT_FOUND,
        ConflictError: HTTPStatus.CONFLICT,
        UnsupportedMediaError: HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
        TooManyAttemptsError: HTTPStatus.TOO_MANY_REQUESTS,
        UpstreamError: HTTPStatus.BAD_GATEWAY,
        UnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
        OvertureError: HTTPStatus.INTERNAL_SERVER_ERROR,
    }
)


def status_of(failure: OvertureError) -> HTTPStatus:
    """The status *failure* is answered with."""
    return next(STATUSES[kind] for kind in type(failure).mro() if kind in STATUSES)


def _error(
    body: ErrorResponse | ValidationErrorResponse,
    status: int,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Serialise an error body, which redacts its free text, as the response."""
    return JSONResponse(
        body.model_dump(mode="json"), status_code=status, headers=headers
    )


async def http_exception_handler(
    _request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """Return a routing or framework error, with the headers it names.

    A 405 names the methods the path allows in ``Allow``, as RFC 9110 requires.
    """
    return _error(ErrorResponse(detail=str(exc.detail)), exc.status_code, exc.headers)


async def overture_error_handler(request: Request, exc: OvertureError) -> JSONResponse:
    """Return a failure Overture expects, and leave its reason for the log."""
    note_failure(request.scope, exc)
    return _error(ErrorResponse(detail=str(exc)), status_of(exc))


async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return where and why a request failed validation, never what it sent."""
    issues = [
        ValidationIssue(loc=list(error["loc"]), msg=error["msg"], type=error["type"])
        for error in exc.errors()
    ]
    return _error(
        ValidationErrorResponse(detail=issues), HTTPStatus.UNPROCESSABLE_CONTENT
    )


def register_error_handlers(app: FastAPI) -> None:
    """Answer every expected failure; ``RequestLogging`` answers the others.

    Starlette types a handler as taking any Exception; each of these takes
    only the type it is registered for, which Starlette guarantees.
    """
    app.add_exception_handler(
        StarletteHTTPException, cast("Any", http_exception_handler)
    )
    app.add_exception_handler(OvertureError, cast("Any", overture_error_handler))
    app.add_exception_handler(
        RequestValidationError, cast("Any", validation_exception_handler)
    )
