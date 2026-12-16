"""Requests are served ahead of background work on the resources both use."""

lazy from starlette.types import ASGIApp, Receive, Scope, Send

lazy from overture.utils.waiting import waited_on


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
