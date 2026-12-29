from datetime import date

import numpy as np
import pandas as pd
import pytest

from elforecast.config import LOAD_DELAY_DAYS, STOCKHOLM
from elforecast.features import FEATURES, build_frame, last_training_day, load_inputs
from elforecast.store import Store

from .synthetic import fill


def frame_for(store: Store, target: str, day: date) -> pd.DataFrame:
    return build_frame(load_inputs(store, "2024-01-01T00:00:00Z"), target, day, day)


def scramble_after(store: Store, series: str, first_unknown: pd.Timestamp) -> None:
    """Replace every value from `first_unknown` on, as if the future had turned out differently."""
    store.db.execute(
        "UPDATE obs SET value = value * 7 + 1000 WHERE series = ? AND ts >= ?",
        (series, first_unknown.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")),
    )
    store.db.commit()


# An ordinary day, the 23-hour day in March and the 25-hour day in October.
@pytest.mark.parametrize("day", [date(2024, 7, 10), date(2024, 3, 31), date(2024, 10, 27)])
@pytest.mark.parametrize("target", ["price", "consumption"])
def test_features_only_use_what_was_known_at_issue_time(tmp_path, target, day):
    store = Store(tmp_path / "db.sqlite")
    start = pd.Timestamp(day) - pd.Timedelta(days=40)
    fill(
        store,
        start.strftime("%Y-%m-%d"),
        (pd.Timestamp(day) + pd.Timedelta(days=3)).strftime("%Y-%m-%d"),
    )
    before = frame_for(store, target, day)

    # The forecast for `day` is issued the morning before. Prices are known to the end of the
    # issue day, consumption only to the end of the day before it.
    midnight = pd.Timestamp(day, tz=STOCKHOLM)
    scramble_after(store, "price", midnight)
    scramble_after(store, "consumption", midnight - pd.Timedelta(days=LOAD_DELAY_DAYS))
    after = frame_for(store, target, day)

    columns = [*FEATURES[target], "ref", "naive"]
    pd.testing.assert_frame_equal(before[columns], after[columns])
    assert len(before) == 4 * {date(2024, 3, 31): 23, date(2024, 10, 27): 25}.get(day, 24)


def test_price_naive_is_the_same_hour_the_day_before(store):
    frame = frame_for(store, "price", date(2024, 7, 10))
    prices = store.obs("price")
    row = frame[(frame["zone"] == "SE3")].iloc[5]
    assert row["naive"] == pytest.approx(prices.loc[row["ts"] - pd.Timedelta(hours=24), "SE3"])
    assert row["y"] == pytest.approx(prices.loc[row["ts"], "SE3"])


def test_rows_carry_the_swedish_delivery_day(store):
    frame = frame_for(store, "consumption", date(2024, 7, 10))
    assert set(frame["target_date"]) == {"2024-07-10"}
    # Midnight in Sweden is 22:00 UTC the day before in summer.
    assert frame["ts"].min() == pd.Timestamp("2024-07-09T22:00:00Z")
    assert not np.isnan(frame[FEATURES["consumption"]].to_numpy()).any()


def test_training_stops_at_the_last_known_outcome():
    issue = date(2026, 12, 17)
    assert last_training_day("price", issue) == date(2026, 12, 17)
    assert last_training_day("consumption", issue) == date(2026, 12, 16)


def test_the_load_forecast_enters_for_the_delivery_day_itself(store):
    frame = frame_for(store, "consumption", date(2024, 7, 10))
    forecasts = store.obs("load_forecast")
    row = frame[frame["zone"] == "SE3"].iloc[5]
    assert row["operator"] == pytest.approx(forecasts.loc[row["ts"], "SE3"])
    assert row["lf_rel"] == pytest.approx(np.log(row["operator"]) - row["ref"])
    # The last known error is from the same hour two days before delivery.
    then = row["ts"] - pd.Timedelta(hours=48)
    actual = store.obs("consumption").loc[then, "SE3"]
    expected = np.log(actual) - np.log(forecasts.loc[then, "SE3"])
    assert row["lf_error_recent"] == pytest.approx(expected)


def test_a_missing_load_forecast_blanks_its_inputs_and_keeps_the_rows(store):
    day = date(2024, 7, 10)
    midnight = pd.Timestamp(day, tz=STOCKHOLM).tz_convert("UTC")
    store.db.execute(
        "DELETE FROM obs WHERE series = 'load_forecast' AND ts >= ?",
        (midnight.strftime("%Y-%m-%dT%H:%M:%SZ"),),
    )
    store.db.commit()
    frame = frame_for(store, "consumption", day)
    assert len(frame) == 96 and frame["lf_rel"].isna().all()
    assert frame["ref"].notna().all() and frame["operator"].isna().all()
    # The price model does not use the load forecast.
    assert not np.isnan(frame_for(store, "price", day)[FEATURES["price"]].to_numpy()).any()


def test_the_weather_change_is_against_the_issue_day(store):
    frame = frame_for(store, "price", date(2024, 7, 10))
    weather = store.weather("day2")
    germany = weather[weather["point"] == "north_germany"].set_index("ts")["wind100"]
    issue_day = germany[germany.index.tz_convert(STOCKHOLM).date == date(2024, 7, 9)]
    assert len(issue_day) == 24
    row = frame[frame["zone"] == "SE4"].iloc[7]
    assert row["de_wind_change"] == pytest.approx(germany[row["ts"]] - issue_day.mean())
