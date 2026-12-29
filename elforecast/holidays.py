"""Swedish public holidays, plus the three eves when most workplaces are closed."""

from __future__ import annotations

from datetime import date, timedelta
from functools import cache


def easter_sunday(year: int) -> date:
    """Gregorian Easter by the anonymous (Meeus/Jones/Butcher) algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 19 * m) // 433
    month = (h + m - 7 * n + 90) // 25
    day = (h + m - 7 * n + 33 * month + 19) % 32
    return date(year, month, day)


def _first_saturday_from(start: date) -> date:
    return start + timedelta(days=(5 - start.weekday()) % 7)


@cache
def holidays(year: int) -> frozenset[date]:
    easter = easter_sunday(year)
    midsummer_day = _first_saturday_from(date(year, 6, 20))
    return frozenset(
        {
            date(year, 1, 1),
            date(year, 1, 6),
            easter - timedelta(days=2),  # Good Friday
            easter,
            easter + timedelta(days=1),
            date(year, 5, 1),
            easter + timedelta(days=39),  # Ascension Day
            easter + timedelta(days=49),  # Whit Sunday
            date(year, 6, 6),
            midsummer_day - timedelta(days=1),  # Midsummer Eve
            midsummer_day,
            _first_saturday_from(date(year, 10, 31)),  # All Saints' Day
            date(year, 12, 24),
            date(year, 12, 25),
            date(year, 12, 26),
            date(year, 12, 31),
        }
    )


def is_holiday(day: date) -> bool:
    return day in holidays(day.year)
