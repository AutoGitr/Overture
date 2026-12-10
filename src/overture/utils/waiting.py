"""Whether someone is waiting on the work the current task does.

A request is waited on; a run, even one a request started, works through its
queue in the background. Shared resources serve waited-on work first.
"""

lazy import asyncio
lazy import contextvars
lazy import logging
lazy from collections.abc import Generator
lazy from contextlib import contextmanager

lazy from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Methods that change nothing, so their work can stop when nobody waits.
_READS = frozenset({"GET", "HEAD"})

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


class DropAbandonedReads:
    """ASGI middleware: stop answering a read whose client has gone.

    A browser drops the requests of a page it reloads or leaves, but the server
    would still build every answer, such as the whole library list. A few
    quick reloads then queue seconds of work nobody will read ahead of the
    requests the new page makes. A read changes nothing, so it is cancelled
    once its client disconnects; a write always runs to its end.

    It wraps every other middleware, which then never sees a request it
    answers only halfway.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the app, cancelling a read when its client disconnects unanswered."""
        if scope["type"] != "http" or scope["method"] not in _READS:
            await self.app(scope, receive, send)
            return
        # This middleware reads the client's messages, so it hands the app
        # the ones it reads.
        inbox: asyncio.Queue[Message] = asyncio.Queue()
        answered = False

        async def answer(message: Message) -> None:
            nonlocal answered
            await send(message)
            if message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                answered = True

        async def respond() -> None:
            await self.app(scope, inbox.get, answer)

        work = asyncio.create_task(respond())
        try:
            while not work.done():
                heard = asyncio.ensure_future(receive())
                try:
                    await asyncio.wait(
                        {work, heard}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    heard.cancel()
                if heard.cancelled():
                    continue
                message = heard.result()
                inbox.put_nowait(message)
                if message["type"] != "http.disconnect":
                    continue
                if not answered:
                    logger.debug("Client left before %s was answered", scope["path"])
                    work.cancel()
                    await asyncio.wait({work})
                    return
                # Answered already: whatever the app does after it, it finishes.
                break
        except BaseException:
            work.cancel()
            raise
        await work
