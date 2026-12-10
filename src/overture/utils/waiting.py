"""Whether someone is waiting on the work the current task does.

A request is waited on; a run, even one a request started, works through its
queue in the background. Shared resources serve waited-on work first.
"""

lazy import contextvars
lazy from collections.abc import Generator
lazy from contextlib import contextmanager

lazy from starlette.types import ASGIApp, Receive, Scope, Send

_waited_on: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "waited_on", default=False
)


def someone_waits() -> bool:
    """Return whether someone is waiting on the current task's work."""
    return _waited_on.get()


@contextmanager
def waited_on() -> Generator[None]:
    """Mark the work done within the block as waited on."""
    token = _waited_on.set(True)
    try:
        yield
    finally:
        _waited_on.reset(token)


def background_context() -> contextvars.Context:
    """Return a copy of the current context whose work nobody waits on.

    A run started by a request would otherwise inherit the request's place
    ahead of background work.
    """
    context = contextvars.copy_context()
    context.run(_nobody_waits)
    return context


def _nobody_waits() -> None:
    _waited_on.set(False)


class AnswerFirst:
    """ASGI middleware: mark the work an HTTP request does as waited on."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the app, with an HTTP request's work marked as waited on."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with waited_on():
            await self.app(scope, receive, send)
