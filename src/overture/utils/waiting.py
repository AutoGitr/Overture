"""Whether someone is waiting on the work the current task does.

A request is waited on; a run, even one a request started, works through its
queue in the background. Shared resources serve waited-on work first.
"""

lazy import contextvars

_waited_on: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "waited_on", default=False
)


def someone_waits() -> bool:
    """Return whether someone is waiting on the current task's work."""
    return _waited_on.get()


def waited_on() -> contextvars.Token[bool]:
    """Mark the work done within a ``with`` block as waited on."""
    return _waited_on.set(True)


def background_context() -> contextvars.Context:
    """Return a copy of the current context whose work nobody waits on.

    A run started by a request would otherwise inherit the request's place
    ahead of background work.
    """
    context = contextvars.copy_context()
    # ruff: ignore[boolean-positional-value-in-call] -- the variable's value
    context.run(_waited_on.set, False)
    return context
