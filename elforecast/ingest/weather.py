"""Weather forecasts from Open-Meteo (CC BY 4.0, free for non-commercial use, no key).

Two kinds are stored. "day2" is what the forecast said two days before each hour, taken from the
archive of previous model runs. The models train on it, so they never see weather that was not
known in advance. "live" is the current forecast for the coming days, used when a prediction is
issued. It is one day fresher than what the models trained on.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from ..config import POINTS, WEATHER_START
from ..store import Store
from .http import get_json

URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
VARIABLES = {
    "temperature": "temperature_2m",
    "wind10": "wind_speed_10m",
    "wind100": "wind_speed_100m",
    "radiation": "shortwave_radiation",
}
CHUNK_DAYS = 120
REFETCH_DAYS = 5


def parse(data: dict | list, suffix: str) -> dict[str, pd.DataFrame]:
    """One frame per point from Open-Meteo's answer, which is a list when several are asked."""
    answers = data if isinstance(data, list) else [data]
    frames = {}
    for name, answer in zip(POINTS, answers, strict=True):
        hourly = answer["hourly"]
        index = pd.to_datetime(hourly["time"], utc=True)
        frames[name] = pd.DataFrame(
            {column: hourly[f"{variable}{suffix}"] for column, variable in VARIABLES.items()},
            index=index,
            dtype=float,
        )
    return frames


def fetch(kind: str, start: date, end: date) -> dict[str, pd.DataFrame]:
    suffix = "_previous_day2" if kind == "day2" else ""
    data = get_json(
        URL,
        {
            "latitude": ",".join(str(lat) for lat, _ in POINTS.values()),
            "longitude": ",".join(str(lon) for _, lon in POINTS.values()),
            "hourly": ",".join(f"{variable}{suffix}" for variable in VARIABLES.values()),
            "timezone": "UTC",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
        timeout=300,
    )
    return parse(data, suffix)


def _store_range(store: Store, kind: str, start: date, end: date) -> int:
    written = 0
    cursor = start
    while cursor <= end:
        stop = min(cursor + timedelta(days=CHUNK_DAYS - 1), end)
        for point, frame in fetch(kind, cursor, stop).items():
            written += store.put_weather(kind, point, frame)
        cursor = stop + timedelta(days=1)
    return written


def backfill(store: Store, today: date) -> int:
    start = datetime.strptime(WEATHER_START, "%Y-%m-%d").date()
    return _store_range(store, "day2", start, today)


def update(store: Store, today: date) -> int:
    """Refresh the archive up to today and take the live forecast for the next two days."""
    last = store.last_weather("day2")
    start = (last.date() if last is not None else today) - timedelta(days=REFETCH_DAYS)
    written = _store_range(store, "day2", start, today)
    return written + _store_range(store, "live", today, today + timedelta(days=2))
