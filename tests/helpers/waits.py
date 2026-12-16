"""How long a test waits for what must happen before calling it a hang."""

#: Seconds a test waits on an event or task that its own setup guarantees.
#: Reaching it means a hang, never slowness: the waits take milliseconds, and
#: the margin covers a CI runner that stalls under parallel workers and
#: coverage.
HANG_GUARD = 5
