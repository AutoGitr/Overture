"""Shared schema field types, and the rules their values are checked by."""

lazy import re
lazy from typing import Annotated, TypeVar
lazy from urllib.parse import urlsplit

lazy from pydantic import AfterValidator, Field, StringConstraints

lazy from overture.catalog_contract.contract import YOUTUBE_ID_PATTERN
lazy from overture.domain import UNMANAGED_GROUP
lazy from overture.schemas.base import PositiveId
lazy from overture.utils.cron import validate_cron_expression

#: The BLAKE3 hash of an image's bytes, which names it in the image cache.
type ImageHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

#: An 11-character YouTube video ID, as the catalog contract defines it.
type YouTubeId = Annotated[str, Field(pattern=YOUTUBE_ID_PATTERN.pattern)]


def _unique[T](values: list[T]) -> list[T]:
    """Drop repeated values, keeping the first of each in order."""
    return list(dict.fromkeys(values))


_T = TypeVar("_T")

#: Drops a list's repeated values, keeping the first of each. Put it after
#: the list's length limits, so they count what is sent, as the schema says.
UNIQUE = AfterValidator(_unique)

#: A list whose repeated values are dropped. A plain alias rather than a
#: ``type`` statement, so FastAPI sees the list in a query model and reads
#: each repeated parameter into it. A limited list writes its limits first and
#: ends with :data:`UNIQUE` instead.
UniqueList = Annotated[list[_T], UNIQUE]

#: Media-server library identifiers, without repeats.
type LibraryIds = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=128)]],
    Field(max_length=200),
    UNIQUE,
]


#: A five-field crontab expression, with its whitespace normalised.
type CronExpression = Annotated[str, AfterValidator(validate_cron_expression)]


#: Most characters a collection group name has.
GROUP_NAME_LENGTH = 200
#: A character that is not blank. The server's regular expressions count U+0085
#: as whitespace and JSON Schema's count U+FEFF, so both are named for a client
#: to read the pattern as the server does.
NOT_BLANK_PATTERN = r"[^\s\x85\uFEFF]"
#: A name with a character besides blanks and dots, or three dots in a row: a
#: group's name is a URL path segment, and a URL resolves "." and ".." away.
GROUP_NAME_PATTERN = r"[^\s\x85\uFEFF.]|\.{3}"


def check_group_name(name: str) -> str:
    """Refuse a name no stored group can have.

    Raises:
        ValueError: When *name* is the reserved Unmanaged group's, in any case,
            or a URL's "." or "..".
    """
    if name.strip().casefold() == UNMANAGED_GROUP.casefold():
        raise ValueError(
            f'"{UNMANAGED_GROUP}" is reserved for collections without rules'
        )
    if name in {".", ".."}:
        raise ValueError("A group name is more than dots")
    return name


#: A collection group name other than the reserved Unmanaged, without outer
#: spaces; blank when it names none.
type GroupName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=GROUP_NAME_LENGTH),
    AfterValidator(check_group_name),
]

#: The group a managed collection belongs to: every one names a group. The
#: constraints sit with the stripping, where the schema states them all.
type RequiredGroupName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=GROUP_NAME_LENGTH,
        pattern=GROUP_NAME_PATTERN,
    ),
    AfterValidator(check_group_name),
]

#: Collection groups a run covers, without repeats; at least one when given.
type GroupNames = Annotated[
    UniqueList[Annotated[str, Field(min_length=1, max_length=GROUP_NAME_LENGTH)]],
    Field(min_length=1),
]

#: The most collections one run or bulk change may name.
MAX_COLLECTION_IDS = 1000

#: Collections a run or a bulk change names, without repeats; at least one.
type CollectionIds = Annotated[
    list[PositiveId], Field(min_length=1, max_length=MAX_COLLECTION_IDS), UNIQUE
]


def collapse_name(value: str) -> str:
    """Collapse internal whitespace in a name people give something.

    Raises:
        ValueError: When nothing but whitespace is left.
    """
    name = " ".join(value.split())
    if not name:
        raise ValueError("name is required")
    return name


#: A name someone gives a schedule or a saved filter.
type DisplayName = Annotated[
    str,
    Field(max_length=100, pattern=NOT_BLANK_PATTERN),
    AfterValidator(collapse_name),
]


def mdblist_identifier(value: str) -> str:
    """Normalize a list ID or list URL to a fixed-origin API path."""
    value = value.strip()
    if "://" in value:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.netloc not in {"mdblist.com", "www.mdblist.com"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Use an MDBList list ID or an HTTPS mdblist.com list URL")
        path = parsed.path.strip("/")
        if path.startswith("lists/official"):
            raise ValueError(
                "MDBList's API does not serve its official lists; use a user list"
            )
        if path.startswith("franchises/"):
            raise ValueError(
                "MDBList's API does not serve its franchise pages; use a TMDB "
                "franchise condition, or an MDBList list of the franchise's titles"
            )
        value = path.removeprefix("lists/")
    if not re.fullmatch(r"[1-9][0-9]*|[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", value):
        raise ValueError("Use an MDBList list ID or user/list identifier")
    return value
