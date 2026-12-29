from datetime import date

from elforecast.holidays import easter_sunday, is_holiday


def test_easter():
    assert easter_sunday(2024) == date(2024, 3, 31)
    assert easter_sunday(2025) == date(2025, 4, 20)
    assert easter_sunday(2026) == date(2026, 4, 5)
    assert easter_sunday(2027) == date(2027, 3, 28)


def test_moving_holidays():
    assert is_holiday(date(2026, 4, 3))  # Good Friday
    assert is_holiday(date(2026, 5, 14))  # Ascension Day
    assert is_holiday(date(2026, 6, 19))  # Midsummer Eve
    assert is_holiday(date(2026, 10, 31))  # All Saints' Day
    assert is_holiday(date(2025, 11, 1))


def test_fixed_holidays_and_ordinary_days():
    assert is_holiday(date(2026, 12, 24))
    assert is_holiday(date(2026, 6, 6))
    assert not is_holiday(date(2026, 12, 17))
    assert not is_holiday(date(2026, 6, 18))
