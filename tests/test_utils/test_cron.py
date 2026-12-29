"""Unit tests for the zero-dependency 5-field cron parser and evaluator."""

lazy from calendar import monthrange
lazy from collections.abc import Mapping
lazy from datetime import UTC, datetime, timedelta
lazy from zoneinfo import ZoneInfo

lazy import pytest
lazy from hypothesis import given
lazy from hypothesis import strategies as st

lazy from overture.utils.cron import (
    DOW_NAMES,
    MONTH_NAMES,
    CronSchedule,
    next_run_after,
    parse_cron,
    validate_cron_expression,
)


@pytest.mark.parametrize(
    "expression",
    [
        "0 3 * * *",
        "*/15 * * * *",
        "0 */6 * * 1-5",
        "0 0 1 1 *",
        "0 0 * * SUN",
        "0 0 * * 7",
        "0 0 * * 5-7",
        "0 0 * JAN-MAR MON-FRI",
    ],
)
def test_a_valid_expression_is_kept_with_single_spaces(expression: str) -> None:
    assert validate_cron_expression(expression) == expression
    spaced = expression.replace(" ", "  ")
    assert validate_cron_expression(f"  {spaced}  ") == expression


@pytest.mark.parametrize("expression", ["", "   "])
def test_an_expression_is_required(expression: str) -> None:
    with pytest.raises(ValueError, match="cron_expression is required"):
        validate_cron_expression(expression)


@pytest.mark.parametrize(
    "expression",
    [
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 32 * *",
        "* * 0 * *",
        # A digit from another script is not one cron reads.
        "\u0663 * * * *",
        "* * * 13 *",
        "* * * 0 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-2 * * * *",
        "invalid cron format here now",
        # Dates no month has.
        "0 0 31 2 *",
        "0 0 31 4 *",
        "0 0 30 2 */2",
    ],
)
def test_an_invalid_expression_is_refused(expression: str) -> None:
    with pytest.raises(ValueError, match="valid 5-field crontab"):
        validate_cron_expression(expression)


def test_next_run_after_month_and_leap_year() -> None:
    # 2028 is a leap year (Feb 29 exists)
    base = datetime(2028, 2, 28, 12, 0, 0, tzinfo=UTC)
    assert next_run_after("0 0 29 2 *", base) == datetime(
        2028, 2, 29, 0, 0, 0, tzinfo=UTC
    )

    # Year rollover: next January 1st
    base2 = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
    assert next_run_after("0 0 1 1 *", base2) == datetime(
        2027, 1, 1, 0, 0, 0, tzinfo=UTC
    )


def test_scalar_steps_and_wildcard_days() -> None:
    assert parse_cron("5/15 * * * *").minutes == frozenset({5, 20, 35, 50})
    assert next_run_after(
        "0 0 */2 * MON", datetime(2026, 10, 3, tzinfo=UTC)
    ) == datetime(2026, 10, 5, tzinfo=UTC)
    # An impossible month-day is still valid when the weekday can match.
    assert next_run_after("0 0 31 2 MON", datetime(2026, 2, 1, tzinfo=UTC)) == datetime(
        2026, 2, 2, tzinfo=UTC
    )


def test_a_time_without_a_zone_is_refused() -> None:
    naive = datetime(2026, 1, 1)  # ruff: ignore[call-datetime-without-tzinfo] -- the refused input

    with pytest.raises(ValueError, match="timezone-aware"):
        next_run_after("* * * * *", naive)


def test_leap_day_can_be_more_than_five_years_away() -> None:
    assert next_run_after("0 0 29 2 *", datetime(2096, 3, 1, tzinfo=UTC)) == datetime(
        2104, 2, 29, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("expression", "after", "expected"),
    [
        ("30 2 * * *", "2026-03-29T00:00:00+00:00", "2026-03-30T00:30:00+00:00"),
        ("0 4 * * *", "2026-03-28T04:00:00+00:00", "2026-03-29T02:00:00+00:00"),
        ("30 2 * * *", "2026-10-25T00:00:00+00:00", "2026-10-25T00:30:00+00:00"),
        ("30 2 * * *", "2026-10-25T00:30:00+00:00", "2026-10-25T01:30:00+00:00"),
        ("30 2 * * *", "2026-10-25T01:30:00+00:00", "2026-10-26T01:30:00+00:00"),
        ("* * * * *", "2026-10-25T00:59:59+00:00", "2026-10-25T01:00:00+00:00"),
    ],
)
def test_dst_gaps_and_folds(expression: str, after: str, expected: str) -> None:
    result = next_run_after(
        expression, datetime.fromisoformat(after), tz=ZoneInfo("Europe/Stockholm")
    )
    assert result.astimezone(UTC) == datetime.fromisoformat(expected)


def _field(low: int, high: int) -> st.SearchStrategy[str]:
    """One crontab field between *low* and *high*, in each form it is written."""
    value = st.integers(low, high)
    return st.one_of(
        st.just("*"),
        value.map(str),
        st.tuples(value, value).map(lambda pair: f"{min(pair)}-{max(pair)}"),
        st.integers(1, high - low + 1).map(lambda step: f"*/{step}"),
        st.lists(value, min_size=2, max_size=4).map(
            lambda values: ",".join(map(str, values))
        ),
    )


#: Days of the month every month has, so each expression can run.
_EXPRESSIONS = st.tuples(
    _field(0, 59), _field(0, 23), _field(1, 28), _field(1, 12), _field(0, 7)
).map(" ".join)
#: Zones with daylight saving time, one that shifts by half an hour, and
#: one without.
_ZONES = st.sampled_from(
    [
        ZoneInfo("Europe/Stockholm"),
        ZoneInfo("America/New_York"),
        ZoneInfo("Australia/Lord_Howe"),
        ZoneInfo("Asia/Kolkata"),
    ]
)
#: Hypothesis takes naive bounds and gives each time the zone it draws.
_AFTER = st.datetimes(
    min_value=datetime(2000, 1, 1),  # ruff: ignore[call-datetime-without-tzinfo] -- a naive bound
    max_value=datetime(2090, 1, 1),  # ruff: ignore[call-datetime-without-tzinfo] -- a naive bound
    timezones=st.just(UTC),
)


def _runs_at(schedule: CronSchedule, instant: datetime, zone: ZoneInfo) -> bool:
    """Whether the wall clock in *zone* at *instant* is one *schedule* names."""
    local = instant.astimezone(zone)
    weekday = (local.weekday() + 1) % 7
    in_month, in_week = (
        local.day in schedule.days_of_month,
        weekday in schedule.days_of_week,
    )
    day = (
        in_month or in_week
        if schedule.dom_restricted and schedule.dow_restricted
        else in_month and in_week
    )
    return (
        day
        and local.month in schedule.months
        and local.hour in schedule.hours
        and local.minute in schedule.minutes
    )


@given(_EXPRESSIONS, _AFTER, _ZONES)
def test_the_next_run_is_the_first_matching_minute_after_a_time(
    expression: str, after: datetime, zone: ZoneInfo
) -> None:
    schedule = parse_cron(expression)
    found = next_run_after(expression, after, tz=zone)

    assert found > after
    assert _runs_at(schedule, found, zone)
    # Every minute before it, over the next two days, is one it skips.
    minute = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while minute < min(found, after + timedelta(days=2)):
        assert not _runs_at(schedule, minute, zone), minute
        minute += timedelta(minutes=1)


@given(st.text(alphabet="0123456789*/-, JANFEBMONSUNxyz", max_size=40))
def test_any_text_parses_or_is_refused_as_invalid(expression: str) -> None:
    try:
        validate_cron_expression(expression)
    except ValueError:
        return
    assert validate_cron_expression(expression) == " ".join(expression.split())


#: A field as written, with the values it names, worked out apart from the
#: parser.
type _Field = tuple[str, frozenset[int]]


@st.composite
def _written(
    draw: st.DrawFn,
    low: int,
    high: int,
    names: Mapping[str, int] | None = None,
    *,
    cycle: int | None = None,
) -> _Field:
    """One crontab field, by name where it has names, with what it names.

    A field with a *cycle* counts its values round it, as the days of the week
    take 7 for Sunday.
    """

    def spelt(value: int) -> str:
        spellings = [str(value)]
        if names:
            spellings += [
                case(name)
                for name, named in names.items()
                if named == value
                for case in (str.lower, str.upper, str.title)
            ]
        return draw(st.sampled_from(spellings))

    def named(values: range | list[int]) -> frozenset[int]:
        return frozenset(value % cycle if cycle else value for value in values)

    value = st.integers(low, high)
    kind = draw(st.sampled_from(["any", "one", "range", "step", "list"]))
    if kind == "any":
        return "*", named(range(low, high + 1))
    if kind == "one":
        one = draw(value)
        return spelt(one), named([one])
    if kind == "range":
        start, end = sorted((draw(value), draw(value)))
        return f"{spelt(start)}-{spelt(end)}", named(range(start, end + 1))
    if kind == "step":
        step = draw(st.integers(1, high - low + 1))
        start = draw(st.sampled_from(["*", *map(str, range(low, high + 1))]))
        first = low if start == "*" else int(start)
        return f"{start}/{step}", named(range(first, high + 1, step))
    values = draw(st.lists(value, min_size=2, max_size=4))
    return ",".join(map(spelt, values)), named(values)


@given(
    _written(0, 59),
    _written(0, 23),
    _written(1, 31),
    _written(1, 12, MONTH_NAMES),
    _written(0, 7, DOW_NAMES, cycle=7),
)
def test_each_field_names_the_values_its_form_says(
    minutes: _Field, hours: _Field, days: _Field, months: _Field, weekdays: _Field
) -> None:
    fields = (minutes, hours, days, months, weekdays)
    expression = " ".join(written for written, _ in fields)
    either_day = not days[0].startswith("*") and not weekdays[0].startswith("*")
    if not either_day and not any(
        day <= monthrange(2000, month)[1] for month in months[1] for day in days[1]
    ):
        with pytest.raises(ValueError, match="valid 5-field"):
            parse_cron(expression)
        return

    schedule = parse_cron(expression)

    assert (
        schedule.minutes,
        schedule.hours,
        schedule.days_of_month,
        schedule.months,
        schedule.days_of_week,
    ) == tuple(values for _, values in fields)
    assert schedule.dom_restricted is not days[0].startswith("*")
    assert schedule.dow_restricted is not weekdays[0].startswith("*")


def test_no_run_follows_the_last_date_there_is() -> None:
    after = datetime(9999, 12, 31, 23, 59, tzinfo=UTC)
    with pytest.raises(ValueError, match="No matching execution time"):
        next_run_after("0 0 * * *", after)
