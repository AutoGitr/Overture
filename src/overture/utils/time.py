"""Time helpers: every moment is UTC, and the app's ``TZ`` is its own clock.

Overture stores, compares and sends moments in UTC. ``TZ`` is the clock the
server keeps for what it does by the clock: cron schedules, log lines, backup
names and the dates date conditions compare. Browsers show moments on their
own clock.
"""

lazy from datetime import UTC, date, datetime, tzinfo

_MINUTE = 60


def utc_now() -> datetime:
    """Return the current aware UTC datetime."""
    return datetime.now(UTC)


def local_now(timezone: tzinfo) -> datetime:
    """Return the current time in *timezone*, such as the app's ``TZ``."""
    return utc_now().astimezone(timezone)


def format_duration(seconds: float) -> str:
    """Return a length of time: ``250ms``, ``4.5s``, ``2m 3s`` or ``1h 2m 3s``.

    The interface's ``formatDuration`` writes the same, so a log line and the
    page beside it agree.
    """
    seconds = max(seconds, 0)
    if 0 < seconds < 1:
        return f"{round(seconds * 1000)}ms"
    if seconds < _MINUTE:
        return f"{seconds:.1f}".removesuffix(".0") + "s"
    minutes, secs = divmod(int(seconds), _MINUTE)
    hours, minutes = divmod(minutes, 60)
    rest = f"{minutes}m {secs}s"
    return f"{hours}h {rest}" if hours else rest


def parse_calendar_date(value: str | None) -> date | None:
    """Parse a calendar day, as TMDB and Plex write it (``2010-07-16``).

    Jellyfin and Emby write a release as midnight UTC of its day, so the day of
    a timestamp is that day too.
    """
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_utc_datetime(value: str | float | None) -> datetime | None:
    """Parse a timestamp and return an aware UTC datetime.

    Epoch seconds, as Plex writes, and ISO-8601, as Jellyfin and Emby write
    with a ``Z``, are UTC; so is ISO text without an offset.
    """
    if value is None:
        return None

    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except OverflowError, OSError, ValueError:
            return None

    text = str(value).strip()
    if not text:
        return None

    try:
        if text.lstrip("-").isdigit():
            return datetime.fromtimestamp(int(text), tz=UTC)
    except OverflowError, OSError, ValueError:
        return None

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)

    return parsed.astimezone(UTC)
