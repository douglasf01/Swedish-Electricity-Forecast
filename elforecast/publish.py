"""Builds state.json, the one document the web page and the API read."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd

from .config import COVERAGE, LOAD_DELAY_DAYS, STOCKHOLM, TARGETS, UNITS, ZONES, Settings
from .monitor import compare, production
from .store import Store, iso, now_utc

SHOW_DAYS = 9


def _round(value, digits: int = 2):
    return None if value is None or pd.isna(value) else round(float(value), digits)


def _record(scores: pd.DataFrame) -> dict:
    """The live record of the champion forecasts for one target."""
    own = scores[scores["role"] == "champion"]
    if own.empty:
        return {"days": 0, "hours": 0, "daily": [], "zones": {}}

    def summary(rows: pd.DataFrame) -> dict:
        hours = rows["hours"].sum()

        def weighted(column: str) -> float:
            return (rows[column] * rows["hours"]).sum() / hours

        mae, naive = weighted("mae"), weighted("mae_naive")
        return {
            "mae": _round(mae),
            "mae_naive": _round(naive),
            "skill": _round(1 - mae / naive, 4),
            "covered": _round(weighted("covered"), 4),
            "width": _round(weighted("width")),
        }

    daily = production(scores)
    return {
        "days": int(own["target_date"].nunique()),
        "hours": int(own["hours"].sum()),
        "first_day": own["target_date"].min(),
        "last_day": own["target_date"].max(),
        **summary(own),
        "zones": {
            zone: summary(own[own["zone"] == zone]) for zone in ZONES if (own["zone"] == zone).any()
        },
        "daily": [
            {
                "date": day,
                "mae": _round(r.mae),
                "mae_naive": _round(r.mae_naive),
                "covered": _round(r.covered, 4),
            }
            for day, r in daily.iterrows()
        ],
    }


def _model(row) -> dict | None:
    if row is None:
        return None
    return {
        "id": row["model_id"],
        "created_at": row["created_at"],
        "trained_through": row["trained_through"],
        "rows": row["n_rows"],
    }


def build_state(
    store: Store, settings: Settings, today: date, checks: dict[str, list[dict]]
) -> dict:
    since_day = today - timedelta(days=SHOW_DAYS)
    since = iso(pd.Timestamp(since_day, tz=STOCKHOLM))
    backtest = {}
    if settings.backtest_path.exists():
        backtest = json.loads(settings.backtest_path.read_text())

    state = {
        "generated_at": iso(now_utc()),
        "coverage": COVERAGE,
        "gate_hour": settings.gate_hour,
        "zones": list(ZONES),
        "backtest_run_on": backtest.get("run_on"),
        "targets": {},
        "events": store.events(40),
    }
    for target in TARGETS:
        actual = store.obs(target, since)
        forecasts = store.forecasts(target, since_date=since_day.isoformat())
        forecasts = forecasts[forecasts["role"] == "champion"].sort_values("ts")
        scores = store.scores(target)
        champion = store.model_with_role(target, "champion")
        challenger = store.model_with_role(target, "challenger")
        shadow = None
        if champion is not None and challenger is not None:
            shadow = compare(scores, champion["model_id"], challenger["model_id"])

        zones = {}
        for zone in ZONES:
            series = actual[zone].dropna() if zone in actual else pd.Series(dtype=float)
            own = forecasts[forecasts["zone"] == zone]
            zones[zone] = {
                "actual": [[iso(ts), _round(v)] for ts, v in series.items()],
                "forecast": [
                    [
                        iso(r.ts),
                        _round(r.q_low),
                        _round(r.q_mid),
                        _round(r.q_high),
                        _round(r.naive),
                        int(r.late),
                        r.target_date,
                    ]
                    for r in own.itertuples()
                ],
            }
        state["targets"][target] = {
            "unit": UNITS[target],
            # Days after delivery before an outcome is stored and scored. Prices are known
            # before delivery.
            "outcome_delay_days": LOAD_DELAY_DAYS if target == "consumption" else 0,
            "zones": zones,
            "record": _record(scores),
            "backtest": backtest.get("targets", {}).get(target),
            "champion": _model(champion),
            "challenger": _model(challenger),
            "shadow": shadow,
            "checks": checks.get(target, []),
        }
    return state


def write_state(state: dict, settings: Settings) -> None:
    settings.state_path.parent.mkdir(parents=True, exist_ok=True)
    settings.state_path.write_text(json.dumps(state, separators=(",", ":")))
