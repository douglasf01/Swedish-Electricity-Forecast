"""Fetching market data and weather into the store."""

from __future__ import annotations

from datetime import date

from ..store import Store
from . import market, weather


def backfill(store: Store, today: date) -> dict[str, int]:
    """Load the whole history. Takes a few minutes."""
    counts = market.backfill(store, today)
    counts["weather"] = weather.backfill(store, today)
    counts["weather_live"] = weather.update(store, today)
    return counts


def update(store: Store, today: date) -> dict[str, int]:
    return {**market.update(store, today), "weather": weather.update(store, today)}


def sync(store: Store, today: date) -> dict[str, int]:
    """What the daily job calls: the whole history into an empty store, otherwise the new days.
    This is how the first run in a new environment fills its database."""
    empty = store.last_obs("price", "SE3") is None
    return backfill(store, today) if empty else update(store, today)
