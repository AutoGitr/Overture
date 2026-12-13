"""The failures Overture expects, by what they mean to whoever asked.

A failure is an :class:`OvertureError` when its message may be shown: in the
answer to a request, or in a run's log. Each kind says what went wrong, never
how it is answered; ``routers/errors.py`` alone gives a kind its HTTP status.
A module whose callers tell its failures apart subclasses the kind that fits.

Anything else that is raised is a defect. It is logged with its traceback
where the request or the run ends, and shown only as an unexpected error.
"""


class OvertureError(Exception):
    """A failure Overture expects, whose message the user may read.

    The message is redacted where it leaves the process: in the error response
    (``ErrorResponse``), in a run's log and in the log itself.
    """


class InvalidRequestError(OvertureError):
    """What was asked breaks a rule, whatever the state of things."""


class NotSignedInError(OvertureError):
    """Who is asking is not known, or their credentials are wrong."""


class ForbiddenError(OvertureError):
    """Who is asking may not do this."""


class NotFoundError(OvertureError):
    """What was asked for does not exist."""


class ConflictError(OvertureError):
    """The state of things refuses it: a name is taken, a setting is unset."""


class UnsupportedMediaError(OvertureError):
    """What was sent is in a format Overture does not take."""


class TooManyAttemptsError(OvertureError):
    """It was asked too often."""


class UpstreamError(OvertureError):
    """Another service failed the request, or answered what cannot be used."""


class UnavailableError(UpstreamError):
    """Another service cannot answer now; asking again later may work."""
