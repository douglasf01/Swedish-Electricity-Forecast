"""Features for one target, built so that a row only uses what was known when it was forecast.

A forecast for delivery day D+1 is issued in the morning of day D, Swedish time. At that moment:

- prices are known up to the end of day D, because they were published the day before
- consumption is known up to the end of day D-1, because ENTSO-E publishes it an hour behind
- the grid operator's load forecast and the weather forecast cover D+1

Every lagged value is checked against these limits and blanked if it falls later, which happens
for single hours on the days when the clocks change.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .config import LOAD_DELAY_DAYS, POINTS, STOCKHOLM, ZONE_POINTS, ZONES
from .holidays import is_holiday
from .store import Store

SWEDISH_POINTS = [p for p in POINTS if p != "north_germany"]

COMMON = [
    "zone_code",
    "hour",
    "weekday",
    "holiday",
    "doy_sin",
    "doy_cos",
    "temp",
    "temp_roll24",
    "wind100",
    "radiation",
    "se_temp",
    "se_wind100",
    "de_wind100",
    "de_radiation",
]

# Features ending in _rel are differences from a recent level: yesterday's mean price on the
# asinh scale (see `price_scale`), or the mean consumption of the last known week on the log
# scale. The models predict the same kind of difference, so a shift in the level moves the
# inputs and the forecast together.
FEATURES = {
    "price": COMMON
    + [
        "p_lag1d_rel",
        "p_lag2d_rel",
        "p_lag7d_rel",
        "p_all_lag1d_rel",
        "p_day_min_rel",
        "p_day_max_rel",
        "p_week_mean_rel",
        "p_day_mean",
        "c_recent",
        "c_lag7d",
        "se_wind_change",
        "de_wind_change",
        "se_temp_change",
    ],
    "consumption": COMMON
    + [
        "c_recent_rel",
        "c_lag7d_rel",
        "c_lag14d_rel",
        "c_day_mean_rel",
        "c_week_mean",
        "temp_recent",
        "temp_lag7d",
        "lf_rel",
        "lf_error_recent",
        "lf_error_day",
    ],
}

# What each monitored input is called in the drift check on the page.
LABELS = {
    "temp": "the temperature forecast",
    "temp_roll24": "the 24-hour mean of the temperature forecast",
    "wind100": "the wind forecast",
    "radiation": "the sun forecast",
    "se_temp": "the mean temperature forecast across Sweden",
    "se_wind100": "the mean wind forecast across Sweden",
    "de_wind100": "the wind forecast for northern Germany",
    "de_radiation": "the sun forecast for northern Germany",
    "p_lag1d_rel": "yesterday's price against its daily mean",
    "p_lag2d_rel": "the price two days earlier against yesterday's mean",
    "p_lag7d_rel": "the price a week earlier against yesterday's mean",
    "p_all_lag1d_rel": "the mean price of all zones against the zone's own",
    "p_day_min_rel": "yesterday's lowest price against its mean",
    "p_day_max_rel": "yesterday's highest price against its mean",
    "p_week_mean_rel": "the last week's mean price against yesterday's",
    "p_day_mean": "yesterday's mean price",
    "c_recent": "the newest known consumption for the same hour",
    "c_lag7d": "consumption a week earlier",
    "c_recent_rel": "the newest known consumption against the weekly mean",
    "c_lag7d_rel": "consumption a week earlier against the weekly mean",
    "c_lag14d_rel": "consumption two weeks earlier against the weekly mean",
    "c_day_mean_rel": "the last known day's consumption against the weekly mean",
    "c_week_mean": "the mean consumption of the last known week",
    "temp_recent": "the temperature forecast for the newest known day",
    "temp_lag7d": "the temperature forecast a week earlier",
    "se_wind_change": "the wind forecast across Sweden against the issue day's mean",
    "de_wind_change": "the wind forecast for northern Germany against the issue day's mean",
    "se_temp_change": "the temperature forecast across Sweden against the issue day's mean",
    "lf_rel": "the grid operator's load forecast against the weekly mean",
    "lf_error_recent": "the last known error of the grid operator's load forecast for the same hour",
    "lf_error_day": "the error of the grid operator's load forecast over the last known day",
}

PRICE_SCALE = 20.0


def price_scale(price):
    """asinh(price / 20): close to linear for everyday prices, close to a logarithm for spikes,
    and defined for the negative prices that occur."""
    return np.arcsinh(np.asarray(price, dtype=float) / PRICE_SCALE)


def price_unscale(value):
    return np.sinh(np.asarray(value, dtype=float)) * PRICE_SCALE


# Days from the delivery day being forecast back to the last known delivery day, per series.
KNOWN_LAG_DAYS = {"price": 1, "consumption": LOAD_DELAY_DAYS + 1}
# The newest consumption a forecast can use is the same hour this many hours earlier.
RECENT_HOURS = 24 * KNOWN_LAG_DAYS["consumption"]


def last_training_day(target: str, issue_day: date) -> date:
    """The newest delivery day whose outcome a model fitted on `issue_day` may use: the issue
    day itself for prices, and the day before it for consumption."""
    return issue_day - timedelta(days=KNOWN_LAG_DAYS[target] - 1)


@dataclass
class Inputs:
    price: pd.DataFrame  # hourly, one column per zone
    consumption: pd.DataFrame
    load_forecast: pd.DataFrame  # the grid operator's day-ahead forecast of the consumption
    weather: dict[str, pd.DataFrame]  # variable -> hourly frame with one column per point


def load_inputs(store: Store, since: str, live_from: pd.Timestamp | None = None) -> Inputs:
    """Read what the features need. From `live_from` on, the live weather forecast replaces the
    archived one, which is how a prediction for tomorrow gets its weather."""
    table = store.weather("day2", since)
    if live_from is not None:
        live = store.weather("live", since)
        live = live[live["ts"] >= live_from]
        table = pd.concat([table[table["ts"] < live_from], live])
    weather = {
        variable: table.pivot(index="ts", columns="point", values=variable).sort_index()
        for variable in ("temperature", "wind100", "radiation")
    }
    return Inputs(
        store.obs("price", since),
        store.obs("consumption", since),
        store.obs("load_forecast", since),
        weather,
    )


def local_dates(index: pd.DatetimeIndex) -> np.ndarray:
    return np.array(index.tz_convert(STOCKHOLM).date)


def _lag(series: pd.Series, hours: int, target_dates: np.ndarray, known_lag_days: int) -> pd.Series:
    """The value `hours` earlier, blanked where that hour was not yet known at issue time."""
    shifted = series.shift(hours)
    source_dates = local_dates(series.index - pd.Timedelta(hours=hours))
    limit = np.array([d - timedelta(days=known_lag_days) for d in target_dates])
    return shifted.where(source_dates <= limit)


def _daily(series: pd.Series, dates: np.ndarray, how: str) -> pd.Series:
    """A statistic per Swedish calendar day, blank for days with fewer than 23 known hours."""
    grouped = series.groupby(dates)
    return grouped.agg(how).where(grouped.count() >= 23)


def _from_day(daily: pd.Series, target_dates: np.ndarray, days_back: int) -> np.ndarray:
    return daily.reindex([d - timedelta(days=days_back) for d in target_dates]).to_numpy()


def build_frame(inputs: Inputs, target: str, start: date, end: date) -> pd.DataFrame:
    """One row per zone and hour for the delivery days from start to end, both included."""
    first = pd.Timestamp(start, tz=STOCKHOLM).tz_convert("UTC")
    last = pd.Timestamp(end + timedelta(days=1), tz=STOCKHOLM).tz_convert("UTC")
    history_start = first - pd.Timedelta(days=22)
    index = pd.date_range(history_start, last, freq="h", inclusive="left")
    dates = local_dates(index)
    local = index.tz_convert(STOCKHOLM)
    wanted = index >= first

    price = inputs.price.reindex(index)
    consumption = inputs.consumption.reindex(index)
    # A forecast of zero or less is a fault in the source, and the features take its logarithm.
    load_forecast = inputs.load_forecast.reindex(index, columns=list(ZONES))
    load_forecast = load_forecast.where(load_forecast > 0)
    temperature = inputs.weather["temperature"].reindex(index)
    wind = inputs.weather["wind100"].reindex(index)
    radiation = inputs.weather["radiation"].reindex(index)

    day_of_year = local.day_of_year.to_numpy()
    calendar = pd.DataFrame(
        {
            "hour": local.hour,
            "weekday": local.day_of_week,
            "holiday": [int(is_holiday(d)) for d in dates],
            "doy_sin": np.sin(2 * np.pi * day_of_year / 365.25),
            "doy_cos": np.cos(2 * np.pi * day_of_year / 365.25),
            "se_temp": temperature[SWEDISH_POINTS].mean(axis=1).to_numpy(),
            "se_wind100": wind[SWEDISH_POINTS].mean(axis=1).to_numpy(),
            "de_wind100": wind["north_germany"].to_numpy(),
            "de_radiation": radiation["north_germany"].to_numpy(),
        },
        index=index,
    )
    all_price_lag1d = _lag(price.reindex(columns=list(ZONES)).mean(axis=1), 24, dates, 1)
    # A price forecast is a change from the issue day's price level, so the price model also
    # gets the weather as a change from the issue day's mean.
    for name, level, series in (
        ("se_wind_change", "se_wind100", wind[SWEDISH_POINTS].mean(axis=1)),
        ("de_wind_change", "de_wind100", wind["north_germany"]),
        ("se_temp_change", "se_temp", temperature[SWEDISH_POINTS].mean(axis=1)),
    ):
        calendar[name] = calendar[level] - _from_day(_daily(series, dates, "mean"), dates, 1)

    frames = []
    for code, zone in enumerate(ZONES):
        points = list(ZONE_POINTS[zone])
        zone_temp = temperature[points].mean(axis=1)
        frame = calendar.copy()
        frame["zone_code"] = code
        frame["temp"] = zone_temp
        frame["temp_roll24"] = zone_temp.rolling(24, min_periods=12).mean()
        frame["wind100"] = wind[points].mean(axis=1)
        frame["radiation"] = radiation[points].mean(axis=1)

        p = price[zone] if zone in price else pd.Series(np.nan, index=index)
        c = consumption[zone] if zone in consumption else pd.Series(np.nan, index=index)
        known = KNOWN_LAG_DAYS["consumption"]
        frame["c_recent"] = _lag(c, RECENT_HOURS, dates, known)
        frame["c_lag7d"] = _lag(c, 168, dates, known)

        if target == "price":
            day_mean = _from_day(_daily(p, dates, "mean"), dates, 1)
            # The reference level. Without it (a missing day) the forecast is not relative.
            frame["ref"] = np.nan_to_num(price_scale(day_mean), nan=0.0)
            frame["p_day_mean"] = day_mean
            lag1d = _lag(p, 24, dates, 1)
            relative = {
                "p_lag1d_rel": lag1d,
                "p_lag2d_rel": _lag(p, 48, dates, 1),
                "p_lag7d_rel": _lag(p, 168, dates, 1),
                "p_all_lag1d_rel": all_price_lag1d,
                "p_day_min_rel": _from_day(_daily(p, dates, "min"), dates, 1),
                "p_day_max_rel": _from_day(_daily(p, dates, "max"), dates, 1),
                "p_week_mean_rel": _from_day(
                    _daily(p, dates, "mean").rolling(7, min_periods=4).mean(), dates, 1
                ),
            }
            for name, values in relative.items():
                frame[name] = price_scale(values) - frame["ref"]
            frame["y"] = p
            # Naive forecast: the same hour of the last known day.
            frame["naive"] = lag1d
            frame["naive_week"] = _lag(p, 168, dates, 1)
        else:
            daily = _daily(c, dates, "mean")
            week_mean = _from_day(daily.rolling(7, min_periods=4).mean(), dates, known)
            frame["ref"] = np.log(week_mean)
            frame["c_week_mean"] = week_mean
            relative = {
                "c_recent_rel": frame["c_recent"],
                "c_lag7d_rel": frame["c_lag7d"],
                "c_lag14d_rel": _lag(c, 336, dates, known),
                "c_day_mean_rel": _from_day(daily, dates, known),
            }
            for name, values in relative.items():
                frame[name] = np.log(values) - frame["ref"]
            frame["temp_recent"] = zone_temp.shift(RECENT_HOURS)
            frame["temp_lag7d"] = zone_temp.shift(168)
            forecast = np.log(load_forecast[zone])
            frame["lf_rel"] = forecast - frame["ref"]
            # How far the grid operator's forecast was off on the last day with a known outcome.
            frame["lf_error_recent"] = np.log(frame["c_recent"]) - forecast.shift(RECENT_HOURS)
            daily_forecast = _daily(load_forecast[zone], dates, "mean")
            frame["lf_error_day"] = np.log(_from_day(daily, dates, known)) - np.log(
                _from_day(daily_forecast, dates, known)
            )
            frame["y"] = c
            # Naive forecast: the same hour one week earlier.
            frame["naive"] = frame["c_lag7d"]
            frame["naive_week"] = frame["c_lag7d"]
            # The grid operator's own forecast, as a second forecast to compare against.
            frame["operator"] = load_forecast[zone]

        frame["zone"] = zone
        frame["target_date"] = [d.isoformat() for d in dates]
        frames.append(frame[wanted])

    result = pd.concat(frames).rename_axis("ts").reset_index()
    # A row without a weather forecast or a reference level cannot be predicted.
    return result[result["temp"].notna() & result["ref"].notna()].reset_index(drop=True)
