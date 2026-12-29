"""Market data from ENTSO-E: what is fetched and under which name it is stored.

Everything is stored as the mean per UTC hour. Prices are in EUR/MWh. Load and generation are
in MW, and the mean of a power over an hour is the energy of that hour in MWh.

When each series is published decides how the features may use it:

- prices for a day come out around 13:00 the day before
- the load arrives about an hour after the fact
- the grid operator's load forecast for a day is due at 10:00 the day before, two hours
  before the bids close
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd

from ..config import LOAD_DELAY_DAYS, MARKET_START, STOCKHOLM, ZONES
from ..store import Store
from . import entsoe

# Each update fetches this many days again, which picks up late corrections and fills gaps.
REFETCH_DAYS = 10
# Requests sent at the same time. The platform allows 400 a minute, and a year takes it about
# fifteen seconds to answer.
WORKERS = 4


@dataclass(frozen=True)
class Series:
    name: str
    params: Callable[[str], dict[str, str]]
    # Days past today that can already be published.
    ahead_days: int = 0
    # Stored only up to the end of the last day that is complete when the forecast is issued.
    delayed: bool = False


SERIES = (
    Series(
        "price",
        lambda code: {"documentType": "A44", "in_Domain": code, "out_Domain": code},
        ahead_days=1,
    ),
    Series(
        "consumption",
        lambda code: {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": code},
        delayed=True,
    ),
    Series(
        "load_forecast",
        lambda code: {"documentType": "A65", "processType": "A01", "outBiddingZone_Domain": code},
        ahead_days=1,
    ),
)


def first_unknown(today: date) -> pd.Timestamp:
    """Midnight, Swedish time, after the last day whose load is complete on `today`."""
    day = today - timedelta(days=LOAD_DELAY_DAYS - 1)
    return pd.Timestamp(day, tz=STOCKHOLM).tz_convert("UTC")


def known(values: pd.Series, today: date) -> pd.Series:
    return values[values.index < first_unknown(today)]


def fetch(series: Series, zone: str, start: date, today: date) -> pd.Series:
    """Hourly means from the start of `start` to as far ahead as the series is published."""
    # The end is two days past the last wanted day, so the last Swedish day is whole in UTC.
    end = today + timedelta(days=series.ahead_days + 2)
    values = entsoe.hourly_mean(entsoe.fetch(series.params(ZONES[zone]), start, end))
    return known(values, today) if series.delayed else values


def _store_all(store: Store, today: date, starts: dict[tuple[str, str], date]) -> dict[str, int]:
    """Fetch every series and zone from its start date, a few at a time, and store them.
    Only the fetching runs in threads. The database is written from this one."""
    jobs = [(series, zone) for series in SERIES for zone in ZONES]
    with ThreadPoolExecutor(WORKERS) as pool:
        fetched = pool.map(
            lambda job: fetch(job[0], job[1], starts[job[0].name, job[1]], today), jobs
        )
        written = {series.name: 0 for series in SERIES}
        for (series, zone), values in zip(jobs, fetched, strict=True):
            written[series.name] += store.put_obs(series.name, zone, values)
    return written


def backfill(store: Store, today: date) -> dict[str, int]:
    """Load the whole history: one request per series, zone and year."""
    start = datetime.strptime(MARKET_START, "%Y-%m-%d").date()
    return _store_all(store, today, {(s.name, zone): start for s in SERIES for zone in ZONES})


def update(store: Store, today: date) -> dict[str, int]:
    """Fetch the last days again and whatever is new."""
    starts = {}
    for series in SERIES:
        for zone in ZONES:
            last = store.last_obs(series.name, zone)
            newest = min(last.date(), today) if last is not None else today
            starts[series.name, zone] = newest - timedelta(days=REFETCH_DAYS)
    return _store_all(store, today, starts)
