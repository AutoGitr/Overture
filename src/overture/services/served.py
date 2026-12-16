"""What a service hands the HTTP layer to send: a file or bytes, and their caching."""

lazy import os
lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from enum import StrEnum
lazy from pathlib import Path


class Keep(StrEnum):
    """How long a browser may keep what is served without asking again."""

    #: It asks every time, as for an image whose URL names a slot, not a file.
    NEVER = "never"
    #: A week, as for a media server's image, which a new version renames.
    A_WEEK = "a_week"
    #: For good, as for an image whose URL names the very bytes served.
    FOREVER = "forever"


@dataclass(frozen=True, slots=True)
class ServedFile:
    """A file on disk to send as it is."""

    path: Path
    media_type: str
    keep: Keep | None = None
    #: The file's stat when the caller already has it, so it is not read again.
    stat: os.stat_result | None = None
    #: The name a browser saves it under, for a download.
    filename: str | None = None
    #: Run once the file is sent, or the sending fails, to remove what held it.
    cleanup: Callable[[], None] | None = None


@dataclass(frozen=True, slots=True)
class ServedBytes:
    """Bytes held in memory to send as they are."""

    content: bytes
    media_type: str
    keep: Keep | None = None
