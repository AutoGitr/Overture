"""Compile collection criteria into a Plex smart-collection media query.

Plex documents the language in its API reference ("Media Queries"): a field
and operator form the parameter name, ``push``/``pop`` open and close a group,
and ``and``/``or`` join its terms. Operators end in ``=``, which also separates
a parameter from its value, so the name is percent-encoded: Plex reads a bare
``title==Alien`` as "title contains =Alien". Tag fields take the keys Plex
lists for the section's values, so names are looked up first; a name Plex does
not list matches nothing, as it would in Plex itself.
"""

lazy import urllib.parse
lazy from collections.abc import Callable, Mapping
lazy from contextlib import suppress
lazy from dataclasses import dataclass
lazy from datetime import UTC, date, datetime, timedelta

lazy from overture.collection_rules.fields import (
    FIELDS,
    PlexField,
    PlexFieldType,
    order_field,
)
lazy from overture.domain import (
    SMART_CUSTOM_ORDER,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
)
lazy from overture.schemas.criteria import FieldCondition, FilterGroup, SourceCondition
lazy from overture.utils.errors import InvalidRequestError

#: A key no Plex tag has, for names the section does not list.
_MISSING_TAG = "-1"

_STRING_OPERATORS: frozendict[FilterOperator, str] = frozendict(
    {
        FilterOperator.IS: "==",
        FilterOperator.IS_NOT: "!==",
        FilterOperator.CONTAINS: "=",
        FilterOperator.DOES_NOT_CONTAIN: "!=",
        FilterOperator.STARTS_WITH: "<=",
        FilterOperator.ENDS_WITH: ">=",
    }
)

_EXACT = frozenset({FilterOperator.IS, FilterOperator.IS_NOT})

#: Plex lists ``>>=`` and ``<<=``; its ``>=`` and ``<=`` are the inclusive bounds.
_NUMBER_OPERATORS: frozendict[FilterOperator, str] = frozendict(
    {
        FilterOperator.IS: "=",
        FilterOperator.IS_NOT: "!=",
        FilterOperator.GT: ">>=",
        FilterOperator.GTE: ">=",
        FilterOperator.LT: "<<=",
        FilterOperator.LTE: "<=",
    }
)

#: Keys by folded name and key, per Plex field; a name can stand for several keys.
type PlexChoices = Mapping[str, Mapping[str, tuple[str, ...]]]
type Pair = tuple[str, str]
#: What a condition compares a field with.
type _Value = str | int | float | bool


def plex_field(field: FilterField) -> PlexField:
    """The Plex definition of a field smart collections can test."""
    plex = FIELDS[field].plex
    if plex is None or not plex.filterable:
        raise InvalidRequestError(f"Plex smart collections cannot test {field}")
    return plex


def tag_keys(
    criteria: FilterGroup, media_type: MediaType, labels: Mapping[str, str]
) -> set[str]:
    """The Plex tag fields whose keys the criteria need looked up.

    Conditions in *labels* are tested through their label.
    """
    keys = {
        plex.key_for(media_type)
        for condition in criteria.field_conditions()
        if condition.key not in labels
        and (plex := plex_field(condition.field)).type == "tag"
    }
    if labels:
        keys.add(plex_field(FilterField.LABEL).key)
    return keys


def choice_keys(choices: list[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """Index a field's listed values by name and by key, ignoring case.

    Plex lists one name under several keys (English as ``en`` and ``en-US``),
    so a name stands for all of them. A name wins over another value's key:
    collections are named by Overture's IDs and keyed by Plex's indexes, both
    small numbers.
    """
    index: dict[str, tuple[str, ...]] = {}
    for key, title in choices:
        index[title.casefold()] = (*index.get(title.casefold(), ()), key)
    for key, _ in choices:
        index.setdefault(key.casefold(), (key,))
    return index


def _op(key: str, operator: str, value: object) -> Pair:
    """Split an operator ending in ``=`` into Plex's parameter name and value."""
    return f"{key}{operator[:-1]}", str(value)


def _group(terms: list[list[Pair]], joiner: str) -> list[Pair]:
    pairs: list[Pair] = []
    for index, term in enumerate(terms):
        if index:
            pairs.append((joiner, "1"))
        pairs.extend(term)
    return pairs


def _nested(terms: list[list[Pair]], joiner: str) -> list[Pair]:
    if len(terms) == 1:
        return terms[0]
    return [("push", "1"), *_group(terms, joiner), ("pop", "1")]


def _epoch(day: date) -> str:
    return str(int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()))


def _decade(operator: FilterOperator, value: float) -> list[Pair]:
    """Test a decade as a year range; Plex ignores ``decade!=``."""
    start = int(value) // 10 * 10
    end = start + 9
    match operator:
        case FilterOperator.IS:
            return _nested(
                [[_op("year", ">=", start)], [_op("year", "<=", end)]], "and"
            )
        case FilterOperator.IS_NOT:
            return _nested(
                [[_op("year", "<<=", start)], [_op("year", ">>=", end)]], "or"
            )
        case FilterOperator.GT:
            return [_op("year", ">>=", end)]
        case FilterOperator.GTE:
            return [_op("year", ">=", start)]
        case FilterOperator.LT:
            return [_op("year", "<<=", start)]
        case _:
            return [_op("year", "<=", end)]


def _whole_units(
    key: str, operator: FilterOperator, value: float, scale: int
) -> list[Pair]:
    """Test a field Overture counts in whole units, such as minutes, as Plex's.

    Overture's 5 minutes is any duration from 5:00 up to 6:00, so each
    comparison becomes a bound in Plex's unit at the edge of that range.
    """
    start, end = int(value) * scale, (int(value) + 1) * scale
    match operator:
        case FilterOperator.IS:
            return _nested([[_op(key, ">=", start)], [_op(key, "<<=", end)]], "and")
        case FilterOperator.IS_NOT:
            return _nested([[_op(key, "<<=", start)], [_op(key, ">=", end)]], "or")
        case FilterOperator.GT:
            return [_op(key, ">=", end)]
        case FilterOperator.GTE:
            return [_op(key, ">=", start)]
        case FilterOperator.LT:
            return [_op(key, "<<=", start)]
        case _:
            return [_op(key, "<<=", end)]


def _tag(key: str, operator: FilterOperator, keys: tuple[str, ...]) -> list[Pair]:
    """A comma joins keys Plex tests together; a negation tests each one."""
    if operator is FilterOperator.IS:
        return [_op(key, "=", ",".join(keys))]
    return _nested([[_op(key, "!=", tag)] for tag in keys], "and")


def _text(key: str, operator: FilterOperator, value: str) -> list[Pair]:
    """Plex fails an exact match on a value holding an apostrophe (HTTP 500).

    It tests the value's start, end and parts whatever it holds: a value
    starting and ending a text is that text unless the text repeats it, and a
    text without the value is not it.
    """
    if "'" not in value or operator not in _EXACT:
        return [_op(key, _STRING_OPERATORS[operator], value)]
    if operator is FilterOperator.IS:
        return _nested([[_op(key, "<=", value)], [_op(key, ">=", value)]], "and")
    return [_op(key, "!=", value)]


def _number(key: str, operator: FilterOperator, value: _Value) -> list[Pair]:
    return [_op(key, _NUMBER_OPERATORS[operator], f"{float(value):g}")]


def _integer(key: str, operator: FilterOperator, value: _Value) -> list[Pair]:
    return [_op(key, _NUMBER_OPERATORS[operator], int(float(value)))]


def _string(key: str, operator: FilterOperator, value: _Value) -> list[Pair]:
    return _text(key, operator, str(value))


def _boolean(key: str, operator: FilterOperator, value: _Value) -> list[Pair]:
    flag = bool(value) is (operator is FilterOperator.IS)
    # A show matches "=0" by any one episode without it, and "!=1" only
    # when no episode has it.
    if not flag and key.startswith("episode."):
        return [_op(key, "!=", 1)]
    return [(key, "1" if flag else "0")]


def _date(key: str, operator: FilterOperator, value: _Value) -> list[Pair]:
    match operator:
        case FilterOperator.IN_LAST:
            return [_op(key, ">>=", f"-{value}d")]
        case FilterOperator.NOT_IN_LAST:
            return [_op(key, "<<=", f"-{value}d")]
        case FilterOperator.BEFORE:
            return [_op(key, "<<=", _epoch(date.fromisoformat(str(value))))]
        case _:
            after = date.fromisoformat(str(value)) + timedelta(days=1)
            return [_op(key, ">>=", str(int(_epoch(after)) - 1))]


#: How a condition on a field of each type is written, but for a tag, whose value
#: stands for the keys Plex lists.
_WRITERS: frozendict[
    PlexFieldType, Callable[[str, FilterOperator, _Value], list[Pair]]
] = frozendict(
    {
        "string": _string,
        "boolean": _boolean,
        "integer": _integer,
        "float": _number,
        "date": _date,
    }
)


def _field_pairs(
    condition: FieldCondition, media_type: MediaType, choices: PlexChoices
) -> list[Pair]:
    if condition.field is FilterField.DECADE:
        return _decade(condition.operator, float(condition.value))
    plex = plex_field(condition.field)
    key = plex.key_for(media_type)
    operator, value = condition.operator, condition.value
    if plex.type == "tag":
        keys = choices.get(key, {}).get(str(value).casefold(), (_MISSING_TAG,))
        return _tag(key, operator, keys)
    if plex.scale != 1:
        return _whole_units(key, operator, float(value), plex.scale)
    return _WRITERS[plex.type](key, operator, value)


def _label_pairs(
    label: str, operator: FilterOperator, choices: PlexChoices
) -> list[Pair]:
    key = plex_field(FilterField.LABEL).key
    keys = choices.get(key, {}).get(label.casefold(), (_MISSING_TAG,))
    return _tag(key, operator, keys)


def _condition_pairs(
    condition: FieldCondition | SourceCondition,
    media_type: MediaType,
    choices: PlexChoices,
    labels: Mapping[str, str],
) -> list[Pair]:
    """A source's label holds its items; a field's holds the items matching it."""
    if isinstance(condition, SourceCondition):
        return _label_pairs(labels[condition.key], condition.operator, choices)
    if condition.key in labels:
        return _label_pairs(labels[condition.key], FilterOperator.IS, choices)
    return _field_pairs(condition, media_type, choices)


def _group_pairs(
    group: FilterGroup,
    media_type: MediaType,
    choices: PlexChoices,
    labels: Mapping[str, str],
) -> list[Pair]:
    terms: list[list[Pair]] = [
        _condition_pairs(condition, media_type, choices, labels)
        for condition in group.conditions
    ]
    terms.extend(
        [
            ("push", "1"),
            *_group_pairs(nested, media_type, choices, labels),
            ("pop", "1"),
        ]
        for nested in group.groups
        if not nested.is_empty()
    )
    return _group(terms, "and" if group.mode == "all" else "or")


#: The operators written for each field type. A boolean's "is not" is written as
#: "is" of the other value, so Plex's "!=" is covered as well.
_OPERATORS: frozendict[PlexFieldType, frozenset[str]] = frozendict(
    {
        "string": frozenset(_STRING_OPERATORS.values()),
        "integer": frozenset(_NUMBER_OPERATORS.values()),
        "float": frozenset(_NUMBER_OPERATORS.values()),
        "tag": frozenset({"=", "!="}),
        "boolean": frozenset({"=", "!="}),
        "date": frozenset({">>=", "<<="}),
    }
)


def plex_operators(plex_type: PlexFieldType) -> frozenset[str]:
    """The Plex operators Overture writes for a field type."""
    return _OPERATORS[plex_type]


def plex_sort(order: CollectionOrder) -> str:
    """Name a collection order as a Plex sort parameter."""
    if order is CollectionOrder.RANDOM:
        return "random"
    field = order_field(order)
    plex = FIELDS[field].plex if field is not None else None
    if plex is None:
        raise InvalidRequestError(SMART_CUSTOM_ORDER)
    key = "titleSort" if field is FilterField.TITLE else plex.key
    return f"{key}:desc" if order.value.endswith(".desc") else key


def compile_plex_query(
    criteria: FilterGroup,
    *,
    media_type: MediaType,
    order: CollectionOrder,
    limit: int | None,
    choices: PlexChoices,
    labels: Mapping[str, str],
) -> str:
    """Compile criteria, sort and limit into a smart collection query string.

    *labels* names the label Overture keeps on each source condition's items,
    and on the items matching each field condition Plex cannot test.
    """
    pairs: list[Pair] = [("sort", plex_sort(order))]
    if limit is not None:
        pairs.append(("limit", str(limit)))
    pairs.extend(_group_pairs(criteria, media_type, choices, labels))
    return urllib.parse.urlencode(pairs, quote_via=urllib.parse.quote)


class UnmappableFilterError(InvalidRequestError):
    """A Plex filter with terms Overture's criteria cannot express."""

    def __init__(self, terms: list[str]) -> None:
        self.terms = terms
        super().__init__(
            "Overture cannot express these Plex filters: " + ", ".join(terms)
        )


@dataclass(slots=True, frozen=True)
class DecompiledQuery:
    """The criteria, sort and limit a Plex smart filter stands for."""

    criteria: FilterGroup
    order: CollectionOrder
    limit: int | None


#: Tag names by Plex field and tag key, as the section lists them.
type PlexNames = Mapping[str, Mapping[str, str]]
type _Term = FieldCondition | FilterGroup
type _Operand = tuple[FilterOperator, _Value]

_STRING_FROM_PLEX = {plex: ours for ours, plex in _STRING_OPERATORS.items()}
_NUMBER_FROM_PLEX = {plex: ours for ours, plex in _NUMBER_OPERATORS.items()}


def plex_field_keys(media_type: MediaType) -> dict[str, FilterField]:
    """The field each Plex key in a section of *media_type* names."""
    keys: dict[str, FilterField] = {}
    for field, spec in FIELDS.items():
        if spec.plex is not None and spec.plex.filterable:
            keys.setdefault(spec.plex.key_for(media_type), field)
    return keys


def plex_term_key(name: str, media_type: MediaType) -> str:
    """The field key of a filter term, as Overture names it.

    Plex Web prefixes the fields of a section's own type (``show.title``),
    which Plex reads the same as the bare key Overture writes.
    """
    return name.rstrip("!<>=").removeprefix(f"{media_type.value}.")


def _order(sort: str) -> CollectionOrder | None:
    for order in CollectionOrder:
        try:
            if plex_sort(order) == sort:
                return order
        except InvalidRequestError:
            continue
    return None


def _from_epoch(value: str, offset: int = 0) -> str:
    moment = datetime.fromtimestamp(int(value) + offset, tz=UTC)
    return moment.date().isoformat()


def _read_string(operator: str, value: str, _scale: int) -> _Operand:
    return _STRING_FROM_PLEX[operator], value


def _read_boolean(operator: str, value: str, _scale: int) -> _Operand:
    # Plex writes "is false" as "!=1", and reads "=0" as well.
    return FilterOperator.IS, (value == "1") is (operator == "=")


def _read_number(operator: str, value: str, scale: int) -> _Operand:
    number = float(value) / scale
    return (
        _NUMBER_FROM_PLEX[operator],
        int(number) if number.is_integer() else number,
    )


def _read_date(operator: str, value: str, _scale: int) -> _Operand:
    if value.startswith("-") and value.endswith("d"):
        days = int(value[1:-1])
        if operator == ">>=":
            return FilterOperator.IN_LAST, days
        return FilterOperator.NOT_IN_LAST, days
    if operator == "<<=":
        return FilterOperator.BEFORE, _from_epoch(value)
    after = date.fromisoformat(_from_epoch(value, 1)) - timedelta(days=1)
    return FilterOperator.AFTER, after.isoformat()


#: How a term on a field of each type is read back, but for a tag's.
_READERS: frozendict[PlexFieldType, Callable[[str, str, int], _Operand]] = frozendict(
    {
        "string": _read_string,
        "boolean": _read_boolean,
        "integer": _read_number,
        "float": _read_number,
        "date": _read_date,
    }
)


class _Decompiler:
    def __init__(self, media_type: MediaType, names: PlexNames) -> None:
        self._media_type = media_type
        self._fields = plex_field_keys(media_type)
        self._names = names
        self.unmappable: list[str] = []

    def condition(self, name: str, value: str) -> FieldCondition | None:
        key = plex_term_key(name, self._media_type)
        operator = f"{name[len(name.rstrip('!<>=')) :]}="
        field = self._fields.get(key)
        plex = FIELDS[field].plex if field is not None else None
        if field is not None and plex is not None:
            with suppress(ValueError, KeyError):
                operator_, operand = self._operand(plex, key, operator, value)
                return FieldCondition(field=field, operator=operator_, value=operand)
        self.unmappable.append(f"{name}={value}")
        return None

    def _operand(
        self, plex: PlexField, key: str, operator: str, value: str
    ) -> _Operand:
        if plex.type != "tag":
            return _READERS[plex.type](operator, value, plex.scale)
        listed = self._names.get(key, {})
        names: set[str] = {
            tag if plex.keyed and tag in listed else listed[tag]
            for tag in value.split(",")
        }
        if len(names) != 1 or operator not in {"=", "!="}:
            raise ValueError
        negated = operator == "!="
        return FilterOperator.IS_NOT if negated else FilterOperator.IS, names.pop()

    def group(self, pairs: list[Pair], start: int) -> tuple[FilterGroup, int]:
        """Read terms up to the matching ``pop``, returning the index after it."""
        terms: list[_Term] = []
        joiners: set[str] = set()
        index = start
        while index < len(pairs):
            name, value = pairs[index]
            index += 1
            if name == "pop":
                break
            if name in {"and", "or"}:
                joiners.add(name)
            elif name == "push":
                nested, index = self.group(pairs, index)
                terms.append(_collapse(nested))
            elif (condition := self.condition(name, value)) is not None:
                terms.append(condition)
        if len(joiners) > 1:
            self.unmappable.append("a group mixing and with or")
        return (
            FilterGroup(
                mode="any" if joiners == {"or"} else "all",
                conditions=[term for term in terms if isinstance(term, FieldCondition)],
                groups=[term for term in terms if isinstance(term, FilterGroup)],
            ),
            index,
        )


#: The year ranges a decade compiles to, by group mode and their operators.
_DECADES: frozendict[tuple[str, FilterOperator, FilterOperator], FilterOperator] = (
    frozendict(
        {
            ("all", FilterOperator.GTE, FilterOperator.LTE): FilterOperator.IS,
            ("any", FilterOperator.LT, FilterOperator.GT): FilterOperator.IS_NOT,
        }
    )
)


#: The ranges a whole-unit "is" and "is not" compile to, read back the same way.
_UNIT_RANGES: frozendict[tuple[str, FilterOperator, FilterOperator], FilterOperator] = (
    frozendict(
        {
            ("all", FilterOperator.GTE, FilterOperator.LT): FilterOperator.IS,
            ("any", FilterOperator.LT, FilterOperator.GTE): FilterOperator.IS_NOT,
        }
    )
)


#: The conditions a range compiles to: its low end and its high end.
_RANGE_ENDS = 2


def _collapse(group: FilterGroup) -> _Term:
    """Read back the groups the compiler emits for one decade or negated tag."""
    conditions = [c for c in group.conditions if isinstance(c, FieldCondition)]
    if group.groups or len(conditions) <= 1 or len(conditions) != len(group.conditions):
        return group
    fields = {condition.field for condition in conditions}
    operators = [condition.operator for condition in conditions]
    values = [condition.value for condition in conditions]
    if fields == {FilterField.YEAR} and len(conditions) == _RANGE_ENDS:
        low, high = values
        decade = _DECADES.get((group.mode, operators[0], operators[1]))
        decade_start = isinstance(low, int) and low % 10 == 0 and high == low + 9
        if decade is not None and decade_start:
            return FieldCondition(field=FilterField.DECADE, operator=decade, value=low)
    (field, *others) = fields
    plex = plex_field(field)
    if not others and plex.scale != 1 and len(conditions) == _RANGE_ENDS:
        low, high = values
        unit = _UNIT_RANGES.get((group.mode, operators[0], operators[1]))
        if unit is not None and isinstance(low, int) and high == low + 1:
            return FieldCondition(field=field, operator=unit, value=low)
    if (
        not others
        and group.mode == "all"
        and set(operators) == {FilterOperator.IS_NOT}
        and len(set(values)) == 1
        and plex.type == "tag"
    ):
        return conditions[0]
    return group


def decompile_plex_query(
    query: str, *, media_type: MediaType, names: PlexNames
) -> DecompiledQuery:
    """Read a Plex smart filter back into criteria, as compiling would write it.

    Raises:
        UnmappableFilterError: When a term has no equivalent criterion.
    """
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    decompiler = _Decompiler(media_type, names)
    order, limit = CollectionOrder.TITLE_ASC, None
    terms: list[Pair] = []
    for name, value in pairs:
        if name == "sort":
            found = _order(value)
            if found is None:
                decompiler.unmappable.append(f"sort={value}")
            else:
                order = found
        elif name == "limit" and value.isdecimal():
            limit = int(value)
        else:
            terms.append((name, value))
    criteria, _ = decompiler.group(terms, 0)
    if decompiler.unmappable:
        raise UnmappableFilterError(decompiler.unmappable)
    return DecompiledQuery(criteria, order, limit)
