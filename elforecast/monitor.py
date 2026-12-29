"""Scoring of past forecasts and the checks that watch for drift.

Four kinds of check, each with a fixed threshold:

- inputs: the share of the last week's inputs that fall outside the range the model was trained
  on. About 2 % is expected, because the range is the 1st to the 99th percentile.
- load forecast: whether the grid operator's forecast for the delivery day was published when
  the consumption forecast was issued.
- errors: the champion against the naive forecast, and against its own recent past.
- intervals: how often the 90 % interval held the outcome over the last two weeks.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import COVERAGE
from .features import LABELS
from .metrics import score
from .store import Store, iso, now_utc

OUTSIDE_RANGE_LIMIT = 0.25
LOAD_FORECAST_LIMIT = 0.9
ERROR_RISE_LIMIT = 1.5
COVERAGE_BAND = (0.80, 0.97)
MIN_DAYS = 7


def score_pending(store: Store) -> int:
    """Score every forecast day whose outcomes have all arrived. Returns the number scored."""
    pending = store.unscored()
    if pending.empty:
        return 0
    scored = 0
    for target, days in pending.groupby("target"):
        since = days["target_date"].min()
        forecasts = store.forecasts(target, since_date=since)
        actual = store.obs(target, iso(forecasts["ts"].min()))
        long = actual.stack().rename("y").rename_axis(["ts", "zone"]).reset_index()
        joined = forecasts.merge(long, on=["ts", "zone"], how="left")
        keys = ["model_id", "zone", "target_date"]
        wanted = set(map(tuple, days[keys].to_numpy()))
        for key, group in joined.groupby(keys):
            if key not in wanted or group["y"].isna().any() or group["late"].any():
                continue
            s = score(group)
            store.put_score(
                (
                    key[0],
                    group["role"].iloc[0],
                    target,
                    key[1],
                    key[2],
                    s["hours"],
                    s["mae"],
                    s["mae_naive"],
                    s["pinball"],
                    s["covered"],
                    s["width"],
                    iso(now_utc()),
                )
            )
            scored += 1
    return scored


def outside_range(
    frame: pd.DataFrame, ranges: dict[str, dict[str, list[float]]]
) -> dict[str, float]:
    """Per input, the share of rows outside the training range of their zone."""
    shares = {}
    for feature, by_zone in ranges.items():
        low = frame["zone"].map({zone: r[0] for zone, r in by_zone.items()})
        high = frame["zone"].map({zone: r[1] for zone, r in by_zone.items()})
        values = frame[feature]
        known = values.notna()
        if known.any():
            shares[feature] = float(((values < low) | (values > high))[known].mean())
    return shares


def _check(name: str, value: float | None, ok: bool | None, text: str) -> dict:
    """ok is None when there is too little data to judge."""
    status = "waiting" if ok is None else ("ok" if ok else "alert")
    return {
        "name": name,
        "value": None if value is None or np.isnan(value) else round(value, 4),
        "status": status,
        "text": text,
    }


def input_check(recent: pd.DataFrame, ranges: dict) -> dict:
    shares = outside_range(recent, ranges)
    if not shares:
        return _check("inputs", None, None, "No recent inputs to compare.")
    worst = max(shares, key=shares.get)
    value = shares[worst]
    return _check(
        "inputs",
        value,
        value <= OUTSIDE_RANGE_LIMIT,
        f"{value:.0%} of the last week's values of {LABELS.get(worst, worst)} lie outside the range the model was "
        f"trained on. The alert limit is {OUTSIDE_RANGE_LIMIT:.0%}.",
    )


def load_forecast_check(delivery_day: pd.DataFrame) -> dict:
    """The grid operator's load forecast is due two hours before the bids close. If it is late,
    the consumption forecast is issued without its strongest input."""
    if delivery_day.empty:
        return _check("load forecast", None, None, "No rows for the delivery day.")
    present = float(delivery_day["operator"].notna().mean())
    return _check(
        "load forecast",
        present,
        present >= LOAD_FORECAST_LIMIT,
        f"The grid operator's load forecast was published for {present:.0%} of the delivery "
        f"day's hours when the forecast was issued. The alert limit is {LOAD_FORECAST_LIMIT:.0%}.",
    )


def production(scores: pd.DataFrame) -> pd.DataFrame:
    """The public record: one row per delivery day, averaged over the zones, from the forecasts
    made by whichever model was champion that day."""
    own = scores[scores["role"] == "champion"]
    return own.groupby("target_date")[["mae", "mae_naive", "pinball", "covered", "width"]].mean()


def error_checks(scores: pd.DataFrame) -> list[dict]:
    daily = production(scores)
    if len(daily) < MIN_DAYS:
        waiting = f"Needs {MIN_DAYS} scored days, has {len(daily)}."
        return [
            _check(n, None, None, waiting) for n in ("against naive", "error level", "intervals")
        ]

    week = daily.tail(7)
    skill = 1 - week["mae"].mean() / week["mae_naive"].mean()
    checks = [
        _check(
            "against naive",
            skill,
            skill > 0,
            f"Over the last 7 scored days the error is {abs(skill):.0%} "
            f"{'below' if skill > 0 else 'above'} the naive forecast's.",
        )
    ]

    before = daily.iloc[:-7].tail(28)
    if len(before) >= MIN_DAYS:
        ratio = week["mae"].mean() / before["mae"].mean()
        checks.append(
            _check(
                "error level",
                ratio,
                ratio <= ERROR_RISE_LIMIT,
                f"The error over the last 7 scored days is {ratio:.2f} times the error over the "
                f"{len(before)} days before. The alert limit is {ERROR_RISE_LIMIT}.",
            )
        )
    else:
        checks.append(_check("error level", None, None, "Needs 14 scored days."))

    covered = daily.tail(14)["covered"].mean()
    low, high = COVERAGE_BAND
    checks.append(
        _check(
            "intervals",
            covered,
            low <= covered <= high,
            f"The {COVERAGE:.0%} interval held {covered:.0%} of the outcomes over the last "
            f"{min(len(daily), 14)} scored days. The alert band is {low:.0%} to {high:.0%}.",
        )
    )
    return checks


def compare(scores: pd.DataFrame, champion: str, challenger: str) -> dict:
    """Mean pinball loss of both models on the zone-days where both were scored."""
    keys = ["zone", "target_date"]
    a = scores[scores["model_id"] == champion].set_index(keys)["pinball"]
    b = scores[scores["model_id"] == challenger].set_index(keys)["pinball"]
    common = a.index.intersection(b.index)
    days = len(set(common.get_level_values("target_date")))
    if not days:
        return {"days": 0, "champion": None, "challenger": None}
    return {
        "days": days,
        "champion": round(float(a[common].mean()), 4),
        "challenger": round(float(b[common].mean()), 4),
    }
