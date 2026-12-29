"""Check a preset with Overture's own models and print it as OvertureDB keeps it.

OvertureDB's preset workflow writes a contributed file to standard input. The
answer is JSON: the file's ``text`` and the integrations it ``requires``, or the
``error`` that keeps anyone from adding it.
"""

lazy import json
lazy import sys
lazy from collections.abc import Iterator
lazy from typing import Any

lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import (
    DIMENSIONS,
    FIELDS,
    dimension_available,
    dimension_field,
    field_available,
    plex_tests,
)
lazy from overture.domain import Integration, MediaType, ServerType, SetDimension
lazy from overture.integrations.tmdb import chart_available
lazy from overture.schemas.collection_presets import CollectionPresetFile, PortableSet
lazy from overture.schemas.criteria import FilterGroup, TmdbChartSource
lazy from overture.services.collections.presets import needed_integrations
lazy from overture.services.collections.sources import SOURCES


def _refusals(file: CollectionPresetFile) -> Iterator[str]:
    """What the file selects by that no media server or source can answer."""
    for media_type, criteria in file.criteria():
        for condition in criteria.field_conditions():
            if not any(
                field_available(condition.field, server, media_type, smart=smart)
                for server in ServerType
                for smart in (False, True)
            ):
                label = FIELDS[condition.field].label
                yield f"{label} cannot select {media_type.plural}"
        for condition in criteria.source_conditions():
            source = condition.source
            if not SOURCES[source.type].holds(media_type):
                yield f"The {source.type} source cannot select {media_type.plural}"
            elif isinstance(source, TmdbChartSource) and not chart_available(
                media_type, source.chart
            ):
                yield f"TMDB has no {source.chart.label} chart of {media_type.plural}"
    for group in file.groups:
        if group.generator is None:
            continue
        dimension = group.generator.dimension
        for media_type in group.generator.media_types:
            if not any(
                dimension_available(dimension, server, media_type)
                for server in ServerType
            ):
                yield f"{DIMENSIONS[dimension].label} cannot select {media_type.plural}"


def _plex_tests(criteria: FilterGroup, media_type: MediaType) -> bool:
    """Whether Plex tests every condition itself, without Overture's labels."""
    return not criteria.source_conditions() and all(
        plex_tests(condition.field, media_type)
        for condition in criteria.field_conditions()
    )


def _set_is_smart(generator: PortableSet) -> bool:
    field = dimension_field(generator.dimension)
    return all(
        (
            generator.dimension is SetDimension.CUSTOM
            or (field is not None and plex_tests(field, media_type))
        )
        and all(
            _plex_tests(criteria, media_type)
            for criteria in generator.criteria_of(media_type)
        )
        for media_type in generator.media_types
    )


def _mark(item: dict[str, Any], *, smart: bool) -> None:
    """Say in the file whether a collection or set is smart, if it says otherwise."""
    if item.get("smart", False) != smart:
        item["smart"] = smart


def published(text: str) -> tuple[str, list[Integration]]:
    """Return a preset's file as OvertureDB keeps it, and what it requires.

    Which media types it holds follows from its contents, and so does whether
    each collection and set is smart: exactly when Plex tests all it selects
    by, and so keeps it current and per user by itself.

    Raises:
        ValueError: Naming what keeps it from being added.
    """
    record = json.loads(text)
    metadata = record.get("preset")
    if metadata is None:
        raise ValueError("Describe the preset")
    contents = CollectionPresetFile.model_validate({**record, "preset": None})
    metadata["media_types"] = sorted(contents.media_types())
    file = CollectionPresetFile.model_validate(record)
    if refusals := list(_refusals(file)):
        raise ValueError("; ".join(refusals))
    for item, collection in zip(
        record.get("collections", []), file.collections, strict=True
    ):
        _mark(
            item,
            smart=all(
                _plex_tests(criteria, media_type)
                for media_type, criteria in collection.criteria.items()
            ),
        )
    for item, group in zip(record.get("groups", []), file.groups, strict=True):
        if group.generator is not None:
            _mark(item["generator"], smart=_set_is_smart(group.generator))
    return (
        json.dumps(record, indent=2, ensure_ascii=False) + "\n",
        needed_integrations(file),
    )


def answer(text: str) -> dict[str, object]:
    """Return what the workflow is told about a preset's file."""
    try:
        checked, requires = published(text)
    except ValidationError as exc:
        places = (".".join(map(str, error["loc"])) for error in exc.errors())
        problems = (error["msg"] for error in exc.errors())
        return {
            "error": "; ".join(
                f"{place}: {problem}" if place else problem
                for place, problem in zip(places, problems, strict=True)
            )
        }
    except ValueError as exc:
        return {"error": str(exc)}
    return {"text": checked, "requires": requires}


if __name__ == "__main__":
    print(json.dumps(answer(sys.stdin.read())))
