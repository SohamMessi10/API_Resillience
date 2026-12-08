from email.utils import formatdate

import pytest

from resilab.retry_after import parse_retry_after

NOW = 1_700_000_000.0  # fixed Unix time so HTTP-date tests do not depend on today


def fixed_now() -> float:
    return NOW


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120.0),
        ("0", 0.0),
        ("  7  ", 7.0),
        ("1.5", 1.5),
        ("+3", 3.0),
        ("-5", 0.0),
        ("-0.5", 0.0),
    ],
)
def test_delay_seconds(value: str, expected: float) -> None:
    assert parse_retry_after(value, wall_time=fixed_now) == expected


def test_http_date_in_future() -> None:
    header = formatdate(NOW + 30, usegmt=True)
    assert parse_retry_after(header, wall_time=fixed_now) == pytest.approx(30.0)


def test_http_date_in_past_is_zero() -> None:
    header = formatdate(NOW - 3600, usegmt=True)
    assert parse_retry_after(header, wall_time=fixed_now) == 0.0


def test_http_date_rfc_example_format() -> None:
    # Example from RFC 9110; far in the past relative to NOW.
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", wall_time=fixed_now) == 0.0


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "soon",
        "12 seconds",
        "1e3",
        "inf",
        "nan",
        "1.2.3",
        ".",
        "-",
        "1_000",
        "Wed, 99 Foo 2015 07:28:00 GMT",
        "\u00b9",  # superscript one: isdigit() is True, float() raises: used to crash the parser
        "\u0663",  # Arabic-Indic three: isdigit() is True and float() reads it as 3
        "\uff11\uff12",  # full-width "12"
    ],
)
def test_garbage_is_none(value: str | None) -> None:
    assert parse_retry_after(value, wall_time=fixed_now) is None


def test_http_date_without_gmt_zone_is_rejected() -> None:
    # "-0000" means "local time, zone unknown": parsedate_to_datetime returns a
    # naive datetime, which cannot be compared to Unix time safely.
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 -0000", wall_time=fixed_now) is None


def test_defaults_to_real_wall_time() -> None:
    assert parse_retry_after("4") == 4.0
