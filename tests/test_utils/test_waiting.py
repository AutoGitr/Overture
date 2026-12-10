"""Requests are waited on; runs work in the background."""

lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient

lazy from overture.utils.waiting import (
    AnswerFirst,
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
