"""A request's work is waited on, ahead of background work."""

lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient

lazy from overture.utils.waiting import someone_waits
lazy from overture.web.answer_first import AnswerFirst


def test_a_request_is_waited_on() -> None:
    app = FastAPI()
    app.add_middleware(AnswerFirst)

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"waited_on": someone_waits()}

    with TestClient(app) as client:
        assert client.get("/probe").json() == {"waited_on": True}
    assert not someone_waits()
