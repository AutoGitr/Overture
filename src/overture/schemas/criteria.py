"""The criteria that select a collection's members: fields, lists and groups."""

lazy from datetime import date
lazy from typing import Annotated, Literal, Self

lazy from pydantic import (
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

lazy from overture.collection_rules.fields import (
    FIELDS,
    OPERATORS,
)
lazy from overture.domain import (
    FieldKind,
    FilterField,
    FilterOperator,
    SourceType,
    TmdbChart,
    TmdbPersonRole,
)
lazy from overture.schemas.base import PositiveId, StrictBaseModel
lazy from overture.schemas.validators import mdblist_identifier
lazy from overture.utils.hashing import text_digest

#: Starts the labels Overture keeps on Plex items for smart collections to test.
SOURCE_LABEL_PREFIX = "overture:"


class FieldCondition(StrictBaseModel):
    """Test one metadata field of an item."""

    kind: Literal["field"] = "field"
    field: FilterField
    operator: FilterOperator = FilterOperator.IS
    #: Days for ``in_last`` and ``not_in_last``; an ISO date for ``before`` and
    #: ``after``.
    value: str | int | float | bool

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        """Accept only the field's operators and normalise the value to its kind."""
        kind = FIELDS[self.field].kind
        if self.operator not in OPERATORS[kind]:
            raise ValueError(
                f"{FIELDS[self.field].label} cannot use the {self.operator} operator"
            )
        self.value = _condition_value(kind, self.operator, value=self.value)
        if FIELDS[self.field].by_id and not (
            isinstance(self.value, str)
            and self.value.isascii()
            and self.value.isdecimal()
        ):
            raise ValueError(f"Choose a {FIELDS[self.field].label.lower()} by its ID")
        return self

    @property
    def label(self) -> str:
        """The label marking the items it matches, for Plex smart collections.

        Plex tests it in place of a field it cannot test itself; collections
        testing the same condition share it.
        """
        return (
            f"{SOURCE_LABEL_PREFIX}field:{self.field.value}:"
            f"{self.operator.value}:{self.value}"
        )


def _condition_value(
    kind: FieldKind, operator: FilterOperator, *, value: str | float | bool
) -> str | int | float | bool:
    if kind is FieldKind.BOOLEAN:
        if isinstance(value, bool):
            return value
        raise ValueError("Choose true or false")
    if kind is FieldKind.NUMBER or operator in {
        FilterOperator.IN_LAST,
        FilterOperator.NOT_IN_LAST,
    }:
        if isinstance(value, bool):
            raise ValueError("Enter a number")
        try:
            number = float(value)
        except ValueError:
            raise ValueError("Enter a number") from None
        if kind is FieldKind.DATE:
            if number < 1 or not number.is_integer():
                raise ValueError("Enter a whole number of days")
            return int(number)
        return int(number) if number.is_integer() else number
    text = str(value).strip()
    if kind is FieldKind.DATE:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError("Enter a date as YYYY-MM-DD") from None
    if not text:
        raise ValueError("Enter a value")
    return text


class TmdbCollectionSource(StrictBaseModel):
    """Movies in one TMDB franchise collection, in release order."""

    type: Literal[SourceType.TMDB_COLLECTION] = SourceType.TMDB_COLLECTION
    collection_id: PositiveId


#: TMDB IDs one TMDB titles source names.
TMDB_ITEM_IDS_MAX = 1000
#: Conditions one criteria group holds.
GROUP_CONDITIONS_MAX = 100
#: Groups one criteria group nests.
GROUP_GROUPS_MAX = 20


class TmdbItemSource(StrictBaseModel):
    """Explicit TMDB movie or show IDs, in the order given."""

    type: Literal[SourceType.TMDB_ITEM] = SourceType.TMDB_ITEM
    tmdb_ids: Annotated[
        list[PositiveId], Field(min_length=1, max_length=TMDB_ITEM_IDS_MAX)
    ]


class TmdbListSource(StrictBaseModel):
    """Public TMDB lists, in their saved order."""

    type: Literal[SourceType.TMDB_LIST] = SourceType.TMDB_LIST
    list_ids: Annotated[list[PositiveId], Field(min_length=1, max_length=50)]


class TmdbPersonSource(StrictBaseModel):
    """Movies or shows credited to a TMDB person in selected roles."""

    type: Literal[SourceType.TMDB_PERSON] = SourceType.TMDB_PERSON
    person_id: PositiveId
    person_name: Annotated[str, Field(max_length=200)] | None = None
    roles: Annotated[list[TmdbPersonRole], Field(min_length=1)] = Field(
        default_factory=lambda: [TmdbPersonRole.ACTOR]
    )


class TmdbChartSource(StrictBaseModel):
    """The top titles of a TMDB chart, such as Popular or Trending this week."""

    type: Literal[SourceType.TMDB_CHART] = SourceType.TMDB_CHART
    chart: TmdbChart
    limit: Annotated[int, Field(ge=1, le=500)] = 100


class MdblistSource(StrictBaseModel):
    """One or more MDBList lists, in source order."""

    type: Literal[SourceType.MDBLIST] = SourceType.MDBLIST
    identifiers: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=500)]],
        Field(min_length=1, max_length=50),
    ]

    @field_validator("identifiers")
    @classmethod
    def validate_identifiers(cls, values: list[str]) -> list[str]:
        """Normalize every MDBList identifier or HTTPS list URL."""
        return [mdblist_identifier(value) for value in values]


class RadarrTagSource(StrictBaseModel):
    """Movies carrying any of the Radarr tags."""

    type: Literal[SourceType.RADARR_TAG] = SourceType.RADARR_TAG
    tags: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]],
        Field(min_length=1, max_length=100),
    ]


class SonarrTagSource(StrictBaseModel):
    """Shows carrying any of the Sonarr tags."""

    type: Literal[SourceType.SONARR_TAG] = SourceType.SONARR_TAG
    tags: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]],
        Field(min_length=1, max_length=100),
    ]


#: A source that is a list of titles, which a library may lack some of. A
#: plain union, so the API's schema of every source stays one flat list.
ListingSource = (
    TmdbCollectionSource
    | TmdbItemSource
    | TmdbListSource
    | TmdbPersonSource
    | TmdbChartSource
    | MdblistSource
)

type CollectionSource = Annotated[
    ListingSource | RadarrTagSource | SonarrTagSource,
    Field(discriminator="type"),
]


class SourceCondition(StrictBaseModel):
    """Test whether an external list holds the item."""

    kind: Literal["source"] = "source"
    operator: Literal[FilterOperator.IS, FilterOperator.IS_NOT] = FilterOperator.IS
    source: CollectionSource

    @property
    def key(self) -> str:
        """Identify the source, so identical sources resolve once."""
        return _source_key.dump_json(self.source).decode()

    @property
    def label(self) -> str:
        """The label marking the source's items, for Plex smart collections.

        A source with one identifier names it, so the label stays readable and
        stable (``overture:tmdb_person:5292:director``); others fall back to a
        digest of the whole source. Collections with the same source share it.
        """
        match self.source:
            case TmdbCollectionSource(collection_id=identity):
                name = str(identity)
            case TmdbPersonSource(person_id=identity, roles=roles):
                name = f"{identity}:{'+'.join(sorted(roles))}"
            case TmdbListSource(list_ids=[identity]):
                name = str(identity)
            case TmdbChartSource(chart=chart, limit=limit):
                name = f"{chart}:{limit}"
            case MdblistSource(identifiers=[identity]):
                name = identity
            case RadarrTagSource(tags=[identity]) | SonarrTagSource(tags=[identity]):
                name = identity
            case _:
                name = text_digest(self.key, 8)
        return f"{SOURCE_LABEL_PREFIX}{self.source.type}:{name}"


_source_key: TypeAdapter[CollectionSource] = TypeAdapter(CollectionSource)

type Condition = Annotated[
    FieldCondition | SourceCondition, Field(discriminator="kind")
]


class FilterGroup(StrictBaseModel):
    """Conditions and nested groups, matched together or individually."""

    mode: Literal["all", "any"] = "all"
    conditions: Annotated[list[Condition], Field(max_length=GROUP_CONDITIONS_MAX)] = (
        Field(default_factory=list[Condition])
    )
    groups: Annotated[list[FilterGroup], Field(max_length=GROUP_GROUPS_MAX)] = Field(
        default_factory=list["FilterGroup"]
    )

    def is_empty(self) -> bool:
        """Return whether this group and all nested groups have no conditions."""
        return not self.conditions and all(group.is_empty() for group in self.groups)

    def source_conditions(self) -> list[SourceCondition]:
        """Every source condition, depth first, in the order sources rank items."""
        return [
            *(
                condition
                for condition in self.conditions
                if isinstance(condition, SourceCondition)
            ),
            *(
                condition
                for group in self.groups
                for condition in group.source_conditions()
            ),
        ]

    def names_titles(self) -> bool:
        """Whether it names titles by TMDB ID, which differ between movies and shows."""
        return any(
            isinstance(condition.source, TmdbItemSource)
            for condition in self.source_conditions()
        )

    def listing_sources(self) -> list[ListingSource]:
        """The included lists, which can hold titles the library lacks.

        Radarr and Sonarr tags hold titles the library has or is downloading,
        and an excluded list adds none, so only included TMDB and MDBList lists
        count.
        """
        return [
            condition.source
            for condition in self.source_conditions()
            if condition.operator is FilterOperator.IS
            and not isinstance(condition.source, RadarrTagSource | SonarrTagSource)
        ]

    def field_conditions(self) -> list[FieldCondition]:
        """Every field condition in the tree."""
        return [
            *(
                condition
                for condition in self.conditions
                if isinstance(condition, FieldCondition)
            ),
            *(
                condition
                for group in self.groups
                for condition in group.field_conditions()
            ),
        ]
