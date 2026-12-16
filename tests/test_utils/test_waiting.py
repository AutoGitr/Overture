"""Work marked as waited on, and runs that nobody waits on."""

lazy from overture.utils.waiting import (
    background_context,
    someone_waits,
    waited_on,
)


def test_background_context_is_not_waited_on() -> None:
    with waited_on():
        assert someone_waits()
        assert background_context().run(someone_waits) is False
        assert someone_waits()
