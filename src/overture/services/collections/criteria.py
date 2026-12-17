"""Criteria evaluation and member ordering against synced library metadata."""

lazy import operator as compare
lazy import random
lazy import re
lazy import unicodedata
lazy from collections.abc import Callable, Iterable, Mapping, Sequence
lazy from dataclasses import dataclass
lazy from datetime import UTC, date, datetime, timedelta
lazy from itertools import chain

lazy from overture.collection_rules.fields import FIELDS, order_field
lazy from overture.domain import (
    CollectionOrder,
    FieldKind,
    FilterField,
    FilterOperator,
    TermKind,
)
lazy from overture.repositories.collection_items import CollectionItem, TermSelection
lazy from overture.schemas.criteria import FieldCondition, FilterGroup, SourceCondition

type FieldValue = str | float | date | bool | Sequence[str] | None


@dataclass(slots=True, frozen=True)
class CriteriaContext:
    """What conditions need besides an item's own metadata."""

    #: The items each source holds, keyed by ``SourceCondition.key``.
    sources: Mapping[str, frozenset[int]]
    #: The titles of the other collections each item belongs to; never the
    #: collection being evaluated, so a catch-all keeps what it caught.
    collections: Mapping[int, Sequence[str]]
    #: This moment on the app's clock (``TZ``), whose dates date conditions
    #: compare, as Plex compares them on its own clock.
    now: datetime


#: When a title never played was last played: before any date.
_NEVER = datetime.min.replace(tzinfo=UTC)


def _last_played(item: CollectionItem) -> datetime:
    """A title never played was last played before any date."""
    return item.last_played_at or _NEVER


def _minutes(item: CollectionItem) -> int | None:
    seconds = item.duration_seconds
    return seconds // 60 if seconds is not None else None


def _whole_units(value: int | None, scale: int) -> int | None:
    return value // scale if value is not None else None


def _one(value: str | None) -> list[str]:
    return [value] if value else []


type _Getter = Callable[[CollectionItem], FieldValue]

#: The kind of value each tag field reads from an item's terms.
TERM_FIELDS: Mapping[FilterField, TermKind] = frozendict(
    {
        FilterField.GENRE: TermKind.GENRE,
        FilterField.ACTOR: TermKind.ACTOR,
        FilterField.DIRECTOR: TermKind.DIRECTOR,
        FilterField.WRITER: TermKind.WRITER,
        FilterField.PRODUCER: TermKind.PRODUCER,
        FilterField.COUNTRY: TermKind.COUNTRY,
        FilterField.LABEL: TermKind.LABEL,
        FilterField.NETWORK: TermKind.NETWORK,
        FilterField.ORIGIN_COUNTRY: TermKind.ORIGIN_COUNTRY,
        FilterField.TMDB_KEYWORD: TermKind.TMDB_KEYWORD,
        FilterField.COMPANY: TermKind.COMPANY,
        FilterField.STREAMING: TermKind.STREAMING,
        FilterField.RESOLUTION: TermKind.RESOLUTION,
        FilterField.AUDIO_LANGUAGE: TermKind.AUDIO_LANGUAGE,
        FilterField.SUBTITLE_LANGUAGE: TermKind.SUBTITLE_LANGUAGE,
        FilterField.VIDEO_CODEC: TermKind.VIDEO_CODEC,
        FilterField.AUDIO_CODEC: TermKind.AUDIO_CODEC,
        FilterField.SUBTITLE_CODEC: TermKind.SUBTITLE_CODEC,
        FilterField.AUDIO_LAYOUT: TermKind.AUDIO_LAYOUT,
    }
)


def _terms_of(kind: TermKind) -> _Getter:
    return lambda item: item.values(kind)


def criteria_terms(
    criteria: Iterable[FilterGroup], complete: Iterable[TermKind] = ()
) -> TermSelection:
    """The values evaluating *criteria* tests, and the *complete* kinds wholly.

    A tag condition only asks whether a title holds its value, so that value
    is all that needs reading.
    """
    matching: dict[TermKind, set[str]] = {}
    for group in criteria:
        for condition in group.field_conditions():
            if (kind := TERM_FIELDS.get(condition.field)) is not None:
                matching.setdefault(kind, set()).add(str(condition.value).casefold())
    return TermSelection(
        kinds=frozenset(complete),
        matching={kind: frozenset(values) for kind, values in matching.items()},
    )


#: Each field's synced value; fields missing here only Plex evaluates.
_GETTERS: dict[FilterField, _Getter] = {
    **{field: _terms_of(kind) for field, kind in TERM_FIELDS.items()},
    FilterField.TITLE: lambda item: item.title,
    FilterField.TMDB_ID: lambda item: _one(
        str(item.tmdb_id) if item.tmdb_id is not None else None
    ),
    FilterField.TVDB_ID: lambda item: _one(
        str(item.tvdb_id) if item.tvdb_id is not None else None
    ),
    FilterField.IMDB_ID: lambda item: _one(item.imdb_id),
    FilterField.STUDIO: lambda item: item.studio,
    FilterField.EDITION: lambda item: item.edition,
    FilterField.CONTENT_RATING: lambda item: _one(item.content_rating),
    FilterField.YEAR: lambda item: item.year,
    FilterField.DECADE: lambda item: item.year // 10 * 10 if item.year else None,
    FilterField.CRITIC_RATING: lambda item: item.critic_rating,
    FilterField.AUDIENCE_RATING: lambda item: item.audience_rating,
    FilterField.USER_RATING: lambda item: item.user_rating,
    FilterField.DURATION: _minutes,
    FilterField.PLAYS: lambda item: item.plays,
    FilterField.ADDED: lambda item: item.server_added_at,
    FilterField.RELEASED: lambda item: item.release_date,
    FilterField.LAST_PLAYED: _last_played,
    FilterField.UNPLAYED: lambda item: item.unplayed,
    FilterField.IN_PROGRESS: lambda item: item.in_progress,
    FilterField.VERSIONS: lambda item: item.versions,
    FilterField.FILE_SIZE: lambda item: _whole_units(
        item.file_size_bytes, 1_000_000_000
    ),
    FilterField.BITRATE: lambda item: _whole_units(item.bitrate_kbps, 1000),
    FilterField.HDR: lambda item: item.hdr,
    FilterField.DOLBY_VISION: lambda item: item.dolby_vision,
    FilterField.HDR10_PLUS: lambda item: item.hdr10_plus,
    FilterField.ATMOS: lambda item: item.atmos,
    FilterField.FOLDER: lambda item: item.folder_path,
    FilterField.ORIGINAL_LANGUAGE: lambda item: _one(item.original_language),
    FilterField.TMDB_RATING: lambda item: item.tmdb_rating,
    FilterField.TMDB_VOTES: lambda item: item.tmdb_votes,
    FilterField.SHOW_STATUS: lambda item: _one(item.show_status),
    FilterField.LAST_AIRED: lambda item: item.last_aired,
}
_VALUES: frozendict[FilterField, _Getter] = frozendict(_GETTERS)


def field_value(
    item: CollectionItem, field: FilterField, collections: Sequence[str] = ()
) -> FieldValue:
    """The item's synced value of a field; lists for tag fields."""
    if field is FilterField.COLLECTION:
        return collections
    if field is FilterField.IN_COLLECTION:
        return bool(collections)
    getter = _VALUES.get(field)
    return getter(item) if getter else None


def _lacks(text: str, part: str) -> bool:
    return part not in text


#: What each operator a text field takes tests.
_TEXT_TESTS: frozendict[FilterOperator, Callable[[str, str], bool]] = frozendict(
    {
        FilterOperator.IS: compare.eq,
        FilterOperator.IS_NOT: compare.ne,
        FilterOperator.CONTAINS: compare.contains,
        FilterOperator.DOES_NOT_CONTAIN: _lacks,
        FilterOperator.STARTS_WITH: str.startswith,
        FilterOperator.ENDS_WITH: str.endswith,
    }
)
#: What each operator a number field takes tests.
_NUMBER_TESTS: frozendict[FilterOperator, Callable[[float, float], bool]] = frozendict(
    {
        FilterOperator.IS: compare.eq,
        FilterOperator.IS_NOT: compare.ne,
        FilterOperator.GT: compare.gt,
        FilterOperator.GTE: compare.ge,
        FilterOperator.LT: compare.lt,
        FilterOperator.LTE: compare.le,
    }
)


#: What a condition compares a field with.
type _Target = str | int | float | bool


def _text(candidate: str, operator: FilterOperator, target: str) -> bool:
    """Compare text as ``FieldKind.ignores_case`` says: ignoring case."""
    return _TEXT_TESTS[operator](candidate.casefold(), target.casefold())


def _number(candidate: float | None, operator: FilterOperator, target: float) -> bool:
    return candidate is not None and _NUMBER_TESTS[operator](candidate, target)


def _date(
    candidate: date | None, operator: FilterOperator, target: str | float, now: datetime
) -> bool:
    """Test a date, or a time as Plex does: days back from this very moment."""
    # Like Plex, an unknown date matches no date condition.
    if candidate is None:
        return False
    if candidate == _NEVER:
        # The first moment has no day before it to fall on west of UTC.
        day = date.min
    elif isinstance(candidate, datetime):
        day = candidate.astimezone(now.tzinfo).date()
    else:
        day = candidate
    if operator in {FilterOperator.IN_LAST, FilterOperator.NOT_IN_LAST}:
        span = timedelta(days=float(target))
        within = (
            candidate >= now - span
            if isinstance(candidate, datetime)
            else day >= now.date() - span
        )
        return within is (operator is FilterOperator.IN_LAST)
    bound = date.fromisoformat(str(target))
    return day < bound if operator is FilterOperator.BEFORE else day > bound


def _text_kind(
    value: FieldValue, operator: FilterOperator, target: _Target, _now: datetime
) -> bool:
    return _text(str(value or ""), operator, str(target))


def _tag_kind(
    value: FieldValue, operator: FilterOperator, target: _Target, _now: datetime
) -> bool:
    values = value if isinstance(value, Sequence) else ()
    found = any(_text(str(entry), FilterOperator.IS, str(target)) for entry in values)
    return found is (operator is FilterOperator.IS)


def _number_kind(
    value: FieldValue, operator: FilterOperator, target: _Target, _now: datetime
) -> bool:
    number = value if isinstance(value, int | float) else None
    return _number(number, operator, float(target))


def _date_kind(
    value: FieldValue, operator: FilterOperator, target: _Target, now: datetime
) -> bool:
    return _date(value if isinstance(value, date) else None, operator, target, now)


def _boolean_kind(
    value: FieldValue, operator: FilterOperator, target: _Target, _now: datetime
) -> bool:
    return (bool(value) == target) is (operator is FilterOperator.IS)


#: How a field of each kind is tested.
_KIND_TESTS: frozendict[
    FieldKind, Callable[[FieldValue, FilterOperator, _Target, datetime], bool]
] = frozendict(
    {
        FieldKind.TEXT: _text_kind,
        FieldKind.TAG: _tag_kind,
        FieldKind.NUMBER: _number_kind,
        FieldKind.DATE: _date_kind,
        FieldKind.BOOLEAN: _boolean_kind,
    }
)


def _matches_field(
    item: CollectionItem, condition: FieldCondition, context: CriteriaContext
) -> bool:
    value = field_value(item, condition.field, context.collections.get(item.id, ()))
    test = _KIND_TESTS[FIELDS[condition.field].kind]
    return test(value, condition.operator, condition.value, context.now)


def _matches_source(
    item: CollectionItem, condition: SourceCondition, context: CriteriaContext
) -> bool:
    found = (item.id) in context.sources.get(condition.key, ())
    return found if condition.operator is FilterOperator.IS else not found


def _matches(
    item: CollectionItem, group: FilterGroup, context: CriteriaContext
) -> bool:
    results = chain(
        (
            _matches_source(item, condition, context)
            if isinstance(condition, SourceCondition)
            else _matches_field(item, condition, context)
            for condition in group.conditions
        ),
        (
            _matches(item, nested, context)
            for nested in group.groups
            if not nested.is_empty()
        ),
    )
    return all(results) if group.mode == "all" else any(results)


def evaluate(
    items: Sequence[CollectionItem], criteria: FilterGroup, context: CriteriaContext
) -> list[CollectionItem]:
    """Return the items matching the criteria, keeping their order."""
    if criteria.is_empty():
        return []
    return [item for item in items if _matches(item, criteria, context)]


_DIGITS = re.compile(r"(\d+)", re.ASCII)
_LEADING_PUNCTUATION = re.compile(r"^\W+")


def title_key(item: CollectionItem) -> tuple[str | int, ...]:
    """Order titles by sort title, numbers by their value.

    Case, accents and leading punctuation are ignored, so ``'71`` sorts
    among the numbers and ``À Nous la Liberté`` among the A's.
    """
    text = unicodedata.normalize("NFKD", item.sort_title or item.title)
    folded = "".join(char for char in text if not unicodedata.combining(char))
    parts: list[str] = _DIGITS.split(_LEADING_PUNCTUATION.sub("", folded.casefold()))
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts))


type _SortKey = tuple[str | int, ...] | float | date


def _sort_key(item: CollectionItem, field: FilterField) -> _SortKey | None:
    if field is FilterField.TITLE:
        return title_key(item)
    if field is FilterField.DURATION:
        return item.duration_seconds
    value = field_value(item, field)
    if isinstance(value, bool) or not isinstance(value, float | int | date):
        return None
    return value


def order_items(
    items: Sequence[CollectionItem],
    order: CollectionOrder,
    *,
    source_order: Sequence[int] = (),
    limit: int | None = None,
) -> list[CollectionItem]:
    """Order members, then keep the first *limit* of them.

    ``custom`` keeps the source's order and then the given order. Items without
    a value sort lowest (first ascending, last descending) and titles break ties
    in ascending order.
    """
    if order is CollectionOrder.RANDOM:
        ordered = random.sample(list(items), len(items))
    elif (field := order_field(order)) is None:
        rank = {item_id: index for index, item_id in enumerate(source_order)}
        ordered = sorted(items, key=lambda item: rank.get(item.id, len(rank)))
    else:
        descending = order.value.endswith(".desc")
        by_title = sorted(items, key=lambda item: (title_key(item), item.id))
        keyed = [(_sort_key(item, field), item) for item in by_title]
        known = [(key, item) for key, item in keyed if key is not None]
        unknown = [item for key, item in keyed if key is None]
        # A stable sort keeps the title order among equal values either way.
        known.sort(key=lambda pair: pair[0], reverse=descending)
        ranked = [item for _, item in known]
        ordered = ranked + unknown if descending else unknown + ranked
    return ordered[:limit] if limit is not None else ordered
