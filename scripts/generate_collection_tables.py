"""Render the documentation's tables of what collections can test and be ordered by.

The tables are read from the rules Overture applies, so they cannot say
something else than it does; ``contracts.py`` writes them.
"""

lazy from collections.abc import Callable, Iterable, Sequence
lazy from functools import partial
lazy from typing import get_args

lazy from overture.collection_rules.fields import (
    DIMENSIONS,
    FIELDS,
    OPERATORS,
    available_orders,
    dimension_available,
    field_available,
    field_label,
    field_operators,
    labelled_field,
)
lazy from overture.domain import (
    CollectionOrder,
    FieldKind,
    FilterField,
    FilterOperator,
    Integration,
    MediaType,
    ServerType,
    SetDimension,
    SourceType,
    TmdbChart,
)
lazy from overture.integrations.tmdb import chart_available
lazy from overture.schemas.criteria import ListingSource
lazy from overture.services.collections.sources import (
    SOURCE_LABELS,
    selects_media,
    source_integration,
)

#: How each value kind is named in the tables.
_KIND_NAMES: frozendict[FieldKind, str] = frozendict(
    {
        FieldKind.TEXT: "Text",
        FieldKind.TAG: "Tag",
        FieldKind.NUMBER: "Number",
        FieldKind.DATE: "Date",
        FieldKind.BOOLEAN: "Yes or no",
    }
)
_MEDIA_NAMES: frozendict[MediaType, str] = frozendict(
    {MediaType.MOVIE: "movies", MediaType.SHOW: "shows"}
)
#: What each integration needs to be set up.
_INTEGRATION_NEEDS: frozendict[Integration, str] = frozendict(
    {
        Integration.TMDB: "TMDB",
        Integration.MDBLIST: "MDBList",
        Integration.RADARR: "Radarr",
        Integration.SONARR: "Sonarr",
    }
)
#: Who can hold a collection: each server, and Plex once more for the
#: collections it evaluates itself.
_HOLDERS: tuple[tuple[str, ServerType, bool], ...] = (
    ("Plex, regular", ServerType.PLEX, False),
    ("Plex, smart", ServerType.PLEX, True),
    ("Jellyfin", ServerType.JELLYFIN, False),
    ("Emby", ServerType.EMBY, False),
)
_NONE = "-"


def _alphabetical(rows: Iterable[list[str]]) -> list[list[str]]:
    return sorted(rows, key=lambda row: row[0].casefold())


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """A Markdown table with its columns aligned, as the docs' formatter writes it."""
    body = list(rows)
    widths = [max(len(row[at]) for row in (header, *body)) for at in range(len(header))]
    return "\n".join(
        "| " + " | ".join(map(str.ljust, line, widths, strict=True)) + " |"
        for line in (header, ["-" * width for width in widths], *body)
    )


def _media(available: Callable[[MediaType], bool]) -> str:
    """Name the media types *available* holds for, such as ``Movies, shows``."""
    names = [_MEDIA_NAMES[media] for media in MediaType if available(media)]
    return ", ".join(names).capitalize() or _NONE


def _held_by(available: Callable[[ServerType, bool, MediaType], bool]) -> list[str]:
    """The media types *available* holds for, per kind of collection."""
    return [
        _media(partial(available, server, smart)) for _name, server, smart in _HOLDERS
    ]


def _field_name(field: FilterField) -> str:
    """A field's name, and what a server calling it something else calls it."""
    names: dict[str, list[str]] = {}
    for server in ServerType:
        names.setdefault(field_label(field, server), []).append(server.display_name)
    own = FIELDS[field].label
    others = [
        f"{name} on {' and '.join(servers)}"
        for name, servers in names.items()
        if name != own
    ]
    return f"{own} ({', '.join(others)})" if others else own


def _smart(field: FilterField) -> str:
    """How Plex smart collections test *field*, and the operators they lack."""
    media = _media(
        lambda media: field_available(field, ServerType.PLEX, media, smart=True)
    )
    if media == _NONE:
        return _NONE
    notes: list[str] = []
    if any(labelled_field(field, ServerType.PLEX, media) for media in MediaType):
        notes.append("by label")
    lacking = _media(
        lambda media: (
            field_available(field, ServerType.PLEX, media, smart=True)
            and FilterOperator.IS_NOT
            in {*OPERATORS[FIELDS[field].kind]} - {*field_operators(field, smart=media)}
        )
    )
    if lacking != _NONE:
        scope = "" if lacking == media else f" for {lacking.lower()}"
        notes.append(f"without _is not_{scope}")
    return f"{media} ({', '.join(notes)})" if notes else media


def _criteria(*, tmdb: bool) -> str:
    """The fields collections test, from TMDB's facts or from the servers'."""
    rows: list[list[str]] = []
    for field, spec in FIELDS.items():
        held = _held_by(
            lambda server, smart, media, field=field: field_available(
                field, server, media, smart=smart
            )
        )
        if spec.tmdb is not tmdb or all(cell == _NONE for cell in held):
            continue
        held[1] = _smart(field)
        rows.append([_field_name(field), _KIND_NAMES[spec.kind], *held])
    return _table(
        ["Criterion", "Values", *(name for name, _, _ in _HOLDERS)],
        _alphabetical(rows),
    )


def _operators() -> str:
    return _table(
        ["Values", "Operators"],
        (
            [
                _KIND_NAMES[kind],
                ", ".join(operator.label for operator in OPERATORS[kind]),
            ]
            for kind in FieldKind
        ),
    )


def _sources() -> str:
    """The lists and tags a condition tests membership of."""
    listing = {
        source.model_fields["type"].default for source in get_args(ListingSource)
    }
    return _table(
        ["List or tag", "Selects", "Needs", "Finds missing titles"],
        (
            [
                SOURCE_LABELS[source],
                _media(lambda media, source=source: selects_media(source, media)),
                _INTEGRATION_NEEDS[needed]
                if (needed := source_integration(source))
                else _NONE,
                "Yes" if source in listing else "No",
            ]
            for source in SourceType
        ),
    )


def _charts() -> str:
    return _table(
        ["TMDB chart", "Holds"],
        (
            [
                chart.label,
                _media(lambda media, chart=chart: chart_available(media, chart)),
            ]
            for chart in TmdbChart
        ),
    )


def _orders() -> str:
    return _table(
        ["Order", *(name for name, _, _ in _HOLDERS)],
        (
            [
                order.label,
                *_held_by(
                    lambda server, smart, media, order=order: (
                        order in available_orders(server, media, smart=smart)
                    )
                ),
            ]
            for order in CollectionOrder
        ),
    )


def _dimensions() -> str:
    return _table(
        ["Split by", *(name for name, _, _ in _HOLDERS)],
        _alphabetical(
            [
                DIMENSIONS[dimension].label,
                *_held_by(
                    lambda server, _smart, media, dimension=dimension: (
                        dimension_available(dimension, server, media)
                    )
                ),
            ]
            for dimension in SetDimension
        ),
    )


def _library_status() -> str:
    """The fields custom filters of the library test, and collections never do."""
    return _table(
        ["Library status", "Values", "Titles"],
        _alphabetical(
            [
                spec.label,
                _KIND_NAMES[spec.kind],
                _media(lambda media, spec=spec: media in spec.media_types),
            ]
            for spec in FIELDS.values()
            if spec.library_only
        ),
    )


def render_collection_tables() -> str:
    """Render the tables as the Markdown partial the docs' reference page shows."""
    sections = (
        ("Criteria from the media server", _criteria(tmdb=False)),
        ("Criteria from TMDB", _criteria(tmdb=True)),
        ("Operators", _operators()),
        ("Lists and tags", _sources()),
        ("TMDB charts", _charts()),
        ("Orders", _orders()),
        ("Collection sets", _dimensions()),
        ("Library status", _library_status()),
    )
    return "\n\n".join(f"## {title}\n\n{table}" for title, table in sections) + "\n"
