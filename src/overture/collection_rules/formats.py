"""Restricted templates and seasonal date windows shared by collection workflows."""

lazy import re
lazy import unicodedata
lazy from datetime import date
lazy from string import Formatter
lazy from typing import Annotated

lazy from pydantic import AfterValidator, Field

lazy from overture.domain import ARR_ADDED_TAG
lazy from overture.utils.errors import InvalidRequestError

MAX_COLLECTION_SUMMARY_LENGTH = 10_000


class InvalidFormatError(InvalidRequestError, ValueError):
    """A template, or what it renders to, breaks a rule.

    A ``ValueError`` too, as Pydantic takes one from a validator for a refusal.
    """


#: The longest sort title format, wherever one is set.
SORT_TITLE_FORMAT_LENGTH = 400
#: The longest summary format: room for a full summary and its placeholders.
SUMMARY_FORMAT_LENGTH = MAX_COLLECTION_SUMMARY_LENGTH * 2

_SUMMARY_FIELDS = frozenset(
    {"title", "group", "start_date", "end_date", "summary", "source_summary"}
)
_DAYS_IN_MONTH = (0, 31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def literal_template(value: str) -> str:
    """Quote literal metadata so braces are not interpreted as template fields."""
    return value.replace("{", "{{").replace("}", "}}")


def validate_sort_title_format(value: str) -> str:
    """Allow literal text and named fields without attribute access or formats."""
    for _, name, spec, conversion in Formatter().parse(value):
        if name is not None and (name not in {"title", "group"} or spec or conversion):
            raise InvalidFormatError(
                "Use only {title} and {group} in sort-title templates"
            )
    return value


# Escaped literal braces can double expression length without growing the output.
type SortTitleFormat = Annotated[
    str,
    Field(max_length=SORT_TITLE_FORMAT_LENGTH),
    AfterValidator(validate_sort_title_format),
]


#: A leading article, which Plex leaves out when it sorts by title itself.
_ARTICLE = re.compile(r"^(?:the|an|a)\s+(?=\S)", re.IGNORECASE)


#: The longest sort title Overture sends a server.
_MAX_SORT_TITLE = 200


def sortable(text: str) -> str:
    """Return *text* as Plex sorts it: without a leading article."""
    return _ARTICLE.sub("", text.strip())


def format_sort_title(template: str, *, title: str, group: str | None) -> str:
    """Render a validated template without silently truncating server metadata.

    Plex sorts a set sort title as it is, so the title and group lose their
    leading articles here, as Plex drops them from titles it sorts itself, and
    the result loses the spaces a field left empty leaves at either end.
    """
    result = (
        validate_sort_title_format(template)
        .format(title=sortable(title), group=sortable(group or ""))
        .strip()
    )
    if len(result) > _MAX_SORT_TITLE:
        raise InvalidFormatError(
            f"The formatted sort title must be at most {_MAX_SORT_TITLE} characters"
        )
    return result


#: The sort title a group takes when its separator is turned on without one
#: that starts with the group's name.
GROUPED_SORT_TITLE = "{group} {title}"


def separator_sort_title(template: str | None, group: str) -> str | None:
    """The sort title that heads *group*'s collections, as a separator's.

    It is what *template* puts before the title, which each of their sort
    titles starts with; ``None`` when that is blank, as without a template or
    with ``{title}``, where each sorts by its own name.
    """
    if not template:
        return None
    head = ""
    for literal, name, _, _ in Formatter().parse(validate_sort_title_format(template)):
        head += literal
        if name == "title":
            break
        if name == "group":
            head += sortable(group)
    return head.strip() or None


#: A label or Radarr/Sonarr tag given to a collection's members.
type MemberTagFormat = Annotated[
    str, Field(min_length=1, max_length=200), AfterValidator(validate_sort_title_format)
]


def format_member_tag(template: str, *, title: str, group: str | None) -> str:
    """Render a validated member tag template."""
    result = template.format(title=title, group=group or "").strip()
    if not result:
        raise InvalidFormatError("The member tag renders empty")
    return result[:200]


def format_arr_tag(template: str, *, title: str, group: str | None) -> str:
    """Render a member tag as Radarr and Sonarr accept one: a-z, 0-9 and -."""
    ascii_text = (
        unicodedata.normalize(
            "NFKD", format_member_tag(template, title=title, group=group)
        )
        .encode("ascii", "ignore")
        .decode()
    )
    result = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:200]
    if not result:
        raise InvalidFormatError("The Radarr or Sonarr tag has no letters or digits")
    if result == ARR_ADDED_TAG:
        raise InvalidFormatError(
            f"Overture tags the titles it adds with {ARR_ADDED_TAG!r}; "
            "choose another tag"
        )
    return result


def validate_set_title_format(value: str) -> str:
    """Require the set's value, which keeps each collection's title distinct."""
    names = {
        (name, spec, conversion)
        for _, name, spec, conversion in Formatter().parse(value)
        if name is not None
    }
    if names != {("value", "", None)}:
        raise InvalidFormatError("Use {value} once or more, and no other fields")
    return value


type SetTitleFormat = Annotated[
    str, Field(max_length=200), AfterValidator(validate_set_title_format)
]


def format_set_title(template: str, value: str) -> str:
    """Render a validated set title template."""
    return validate_set_title_format(template).format(value=value).strip()


def validate_summary_format(value: str) -> str:
    """Allow literal text and summary fields without attribute access or formats."""
    for _, name, spec, conversion in Formatter().parse(value):
        if name is not None and (name not in _SUMMARY_FIELDS or spec or conversion):
            raise InvalidFormatError(
                "Use only {title}, {group}, {start_date}, {end_date}, {summary} "
                "and {source_summary} in summary templates"
            )
    return value


type SummaryFormat = Annotated[
    str,
    Field(max_length=SUMMARY_FORMAT_LENGTH),
    AfterValidator(validate_summary_format),
]


def format_summary(
    template: str,
    *,
    title: str,
    group: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    summary: str | None = None,
    source_summary: str | None = None,
) -> str:
    """Render a validated summary template."""
    result = validate_summary_format(template).format(
        title=title,
        group=group or "",
        start_date=start_date or "",
        end_date=end_date or "",
        summary=summary or "",
        source_summary=source_summary or "",
    )
    if len(result) > MAX_COLLECTION_SUMMARY_LENGTH:
        raise InvalidFormatError(
            "The formatted summary must be at most "
            f"{MAX_COLLECTION_SUMMARY_LENGTH} characters"
        )
    return result


def validate_seasonal_mmdd(value: str) -> str:
    """Validate an ``MM-DD`` calendar date."""
    value = value.strip()
    if not re.fullmatch(r"[0-9]{2}-[0-9]{2}", value):
        raise InvalidFormatError(
            "Use MM-DD format for seasonal dates (for example 12-01)"
        )
    month, day = int(value[:2]), int(value[3:])
    if not 1 <= month < len(_DAYS_IN_MONTH) or not 1 <= day <= _DAYS_IN_MONTH[month]:
        raise InvalidFormatError(f"{value!r} is not a valid calendar date")
    return value


type SeasonalDate = Annotated[
    str, Field(min_length=5, max_length=5), AfterValidator(validate_seasonal_mmdd)
]


def is_within_active_window(
    start_mmdd: str | None,
    end_mmdd: str | None,
    today: date,
) -> bool:
    """Return whether *today* falls within the inclusive ``[start, end]`` window.

    Handles year-wrapping ranges such as ``12-31`` through ``01-04``.
    """
    if not start_mmdd or not end_mmdd:
        return True
    start = validate_seasonal_mmdd(start_mmdd)
    end = validate_seasonal_mmdd(end_mmdd)
    current = f"{today.month:02d}-{today.day:02d}"
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def strip_affixes(title: str, *, prefix: str, suffix: str) -> str:
    """Strip configured prefix and suffix from a TMDB collection title."""
    cleaned = title.strip()
    if prefix and cleaned.casefold().startswith(prefix.casefold()):
        cleaned = cleaned[len(prefix) :].strip()
    if suffix and cleaned.casefold().endswith(suffix.casefold()):
        cleaned = cleaned[: -len(suffix)].strip()
    return cleaned or title.strip()
