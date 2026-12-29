"""A small made-up market, so the tests need no network and run in seconds."""

from __future__ import annotations

import numpy as np
import pandas as pd

from elforecast.config import POINTS, STOCKHOLM, ZONE_POINTS, ZONES
from elforecast.store import Store

LEVELS = {"SE1": 1200.0, "SE2": 1700.0, "SE3": 9000.0, "SE4": 2500.0}


def fill(store: Store, start: str, end: str, seed: int = 0) -> None:
    """Hourly prices, consumption, load forecasts and weather from start to end, with daily and weekly patterns
    and a dependence on temperature and wind that a model can learn."""
    index = pd.date_range(start, end, freq="h", tz="UTC", inclusive="left")
    rng = np.random.default_rng(seed)
    local = index.tz_convert(STOCKHOLM)
    hour, weekday, day = (
        local.hour.to_numpy(),
        local.day_of_week.to_numpy(),
        local.day_of_year.to_numpy(),
    )
    steps = np.arange(len(index))

    temperature, wind = {}, {}
    for i, point in enumerate(POINTS):
        slow = pd.Series(rng.normal(0, 1, len(index))).rolling(48, min_periods=1).mean().to_numpy()
        temperature[point] = (
            8
            - 10 * np.cos(2 * np.pi * (day - 15) / 365)
            + 3 * np.sin(2 * np.pi * (hour - 9) / 24)
            - i
            + 25 * slow
        )
        wind[point] = 20 + 10 * np.sin(steps / 50 + i) + rng.normal(0, 1, len(index))
        frame = pd.DataFrame(
            {
                "temperature": temperature[point],
                "wind10": wind[point] * 0.6,
                "wind100": wind[point],
                "radiation": np.maximum(0, 400 * np.sin(np.pi * (hour - 6) / 12)),
            },
            index=index,
        )
        for kind in ("day2", "live"):
            store.put_weather(kind, point, frame)

    mean_wind = np.mean([wind[p] for p in POINTS], axis=0)
    for j, zone in enumerate(ZONES):
        zone_temp = np.mean([temperature[p] for p in ZONE_POINTS[zone]], axis=0)
        shape = (
            1
            + 0.15 * np.sin(2 * np.pi * (hour - 8) / 24)
            - 0.08 * (weekday >= 5)
            - 0.012 * (zone_temp - 8)
        )
        consumption = LEVELS[zone] * shape * (1 + rng.normal(0, 0.01, len(index)))
        price = (
            30
            + 10 * j
            + 25 * np.sin(2 * np.pi * (hour - 9) / 24)
            - 0.8 * (mean_wind - 20)
            + rng.normal(0, 4, len(index))
        )
        # The grid operator's forecast: close to the outcome, with an error of its own.
        load_forecast = consumption * (1 + rng.normal(0, 0.02, len(index)))
        store.put_obs("consumption", zone, pd.Series(consumption, index=index))
        store.put_obs("load_forecast", zone, pd.Series(load_forecast, index=index))
        store.put_obs("price", zone, pd.Series(price, index=index))
