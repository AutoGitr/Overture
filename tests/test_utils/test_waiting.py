"""Requests are waited on; runs work in the background."""

lazy import asyncio

lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient
lazy from starlette.types import Message, Receive, Scope, Send

lazy from overture.utils.waiting import (
    AnswerFirst,
    DropAbandonedReads,
    background_context,
    someone_waits,
    waited_on,
)


def test_a_request_is_waited_on() -> None:
    app = FastAPI()
    app.add_middleware(AnswerFirst)

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"waited_on": someone_waits()}

    with TestClient(app) as client:
        assert client.get("/probe").json() == {"waited_on": True}
    assert not someone_waits()


def test_background_context_is_not_waited_on() -> None:
    with waited_on():
        assert someone_waits()
        assert background_context().run(someone_waits) is False
        assert someone_waits()


class _Client:
    """One HTTP request's client, which can leave before it is answered."""

    def __init__(self) -> None:
        self.left = asyncio.Event()
        self.sent: list[Message] = []
        self._asked = False

    async def receive(self) -> Message:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.left.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: Message) -> None:
        self.sent.append(message)


def _scope(method: str) -> Scope:
    return {"type": "http", "method": method, "path": "/slow"}


async def _run(method: str, app: object) -> tuple[_Client, asyncio.Task[None]]:
    client = _Client()
    task = asyncio.create_task(
        DropAbandonedReads(app)(_scope(method), client.receive, client.send)  # pyright: ignore[reportArgumentType] -- an ASGI app as the test defines it
    )
    await asyncio.sleep(0)
    return client, task


async def test_a_read_stops_when_its_client_leaves() -> None:
    steps: list[str] = []

    async def app(_scope: Scope, _receive: Receive, _send: Send) -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            steps.append("cancelled")
            raise

    client, task = await _run("GET", app)
    client.left.set()
    await asyncio.wait_for(task, 1)

    assert steps == ["cancelled"]
    assert client.sent == []


async def test_a_write_runs_to_its_end_when_its_client_leaves() -> None:
    proceed = asyncio.Event()
    steps: list[str] = []

    async def app(_scope: Scope, receive: Receive, _send: Send) -> None:
        await receive()
        await proceed.wait()
        steps.append("written")

    client, task = await _run("POST", app)
    client.left.set()
    await asyncio.sleep(0)
    proceed.set()
    await asyncio.wait_for(task, 1)

    assert steps == ["written"]


async def test_an_answered_read_finishes_what_follows_its_answer() -> None:
    proceed = asyncio.Event()
    steps: list[str] = []

    async def app(_scope: Scope, receive: Receive, send: Send) -> None:
        assert (await receive())["type"] == "http.request"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
        await proceed.wait()
        steps.append("after the answer")

    client, task = await _run("GET", app)
    await asyncio.sleep(0)
    client.left.set()
    await asyncio.sleep(0)
    proceed.set()
    await asyncio.wait_for(task, 1)

    assert steps == ["after the answer"]
    assert [message["type"] for message in client.sent] == [
        "http.response.start",
        "http.response.body",
    ]


def test_a_read_through_the_app_is_answered() -> None:
    app = FastAPI()
    app.add_middleware(DropAbandonedReads)

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"answered": True}

    with TestClient(app) as client:
        assert client.get("/probe").json() == {"answered": True}


async def test_a_read_is_stopped_when_the_server_stops_it() -> None:
    steps: list[str] = []

    async def app(_scope: Scope, _receive: Receive, _send: Send) -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            steps.append("cancelled")
            raise

    _, task = await _run("GET", app)
    task.cancel()
    await asyncio.wait({task})
    await asyncio.sleep(0)

    assert task.cancelled()
    assert steps == ["cancelled"]
