"""Quantile gradient boosting with conformal calibration of the interval.

One LightGBM model per quantile, shared by the four zones. The raw 5 % and 95 % quantiles are
then moved by a fixed amount per zone so that the interval covered 90 % of the outcomes on days
the model had not seen (conformalized quantile regression).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .config import COVERAGE, QUANTILES, ZONES
from .features import FEATURES, price_scale, price_unscale

ROUNDS = 500
PARAMS = {
    "learning_rate": 0.05,
    "num_leaves": 63,
    "min_data_in_leaf": 40,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "feature_fraction": 0.8,
    "lambda_l2": 1.0,
    "seed": 7,
    "deterministic": True,
    "force_row_wise": True,
    "verbose": -1,
}
# Threads per fit. 0 lets LightGBM use every core.
THREADS = int(os.environ.get("ELFORECAST_THREADS", "0"))
CATEGORICAL = ["zone_code"]


def _forward(target: str, y: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """What the boosters are fitted on: the difference from the recent level in `ref`, on the
    asinh scale for prices and the log scale for consumption. Both are monotone in the outcome,
    so quantiles survive the change of scale."""
    return (price_scale(y) if target == "price" else np.log(y)) - ref


def _backward(target: str, value: np.ndarray, ref: np.ndarray) -> np.ndarray:
    value = value + ref[:, None]
    return price_unscale(value) if target == "price" else np.exp(value)


def conformal_offset(low: np.ndarray, high: np.ndarray, y: np.ndarray) -> float:
    """How far both ends of the interval must move for it to cover `COVERAGE` of `y`.
    Negative when the raw interval is wider than it needs to be."""
    scores = np.maximum(low - y, y - high)
    n = len(scores)
    level = min(1.0, COVERAGE * (1 + 1 / n))
    return float(np.quantile(scores, level))


# Calendar features and the zone code are never "out of range".
NOT_MONITORED = {"zone_code", "hour", "weekday", "holiday", "doy_sin", "doy_cos"}


def feature_ranges(frame: pd.DataFrame, features: list[str]) -> dict[str, dict[str, list[float]]]:
    """The 1st and 99th percentile of each input per zone. The monitor counts how often new
    inputs fall outside them, which is where a tree model has nothing to go on."""
    ranges: dict[str, dict[str, list[float]]] = {}
    for feature in features:
        if feature in NOT_MONITORED:
            continue
        quantiles = frame.groupby("zone")[feature].quantile([0.01, 0.99]).unstack()
        ranges[feature] = {
            zone: [float(low), float(high)] for zone, (low, high) in quantiles.iterrows()
        }
    return ranges


@dataclass
class QuantileModel:
    target: str
    boosters: dict[float, lgb.Booster] = field(default_factory=dict)
    offsets: dict[str, float] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    # The inputs the model was fitted on. A saved model keeps its own list, so a model in use
    # still predicts after the code has moved on to other inputs.
    features: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.features:
            self.features = list(FEATURES[self.target])

    def _fit_boosters(self, frame: pd.DataFrame) -> dict[float, lgb.Booster]:
        x = frame[self.features]
        y = _forward(self.target, frame["y"].to_numpy(), frame["ref"].to_numpy())
        boosters = {}
        for quantile in QUANTILES:
            params = {"objective": "quantile", "alpha": quantile, "num_threads": THREADS, **PARAMS}
            data = lgb.Dataset(x, label=y, categorical_feature=CATEGORICAL)
            boosters[quantile] = lgb.train(params, data, num_boost_round=ROUNDS)
        return boosters

    def _fitted_scale(self, boosters: dict[float, lgb.Booster], frame: pd.DataFrame) -> np.ndarray:
        """The three quantiles on the scale the boosters were fitted on, one row per frame row."""
        x = frame[self.features]
        raw = np.column_stack([boosters[q].predict(x) for q in QUANTILES])
        # Separate models can cross. Sorting each row puts the quantiles back in order.
        return np.sort(raw, axis=1)

    def fit(self, frame: pd.DataFrame, calibration_days: int = 28) -> QuantileModel:
        """Fit on every row with a known outcome.

        The interval offsets come from a first fit that leaves out the last `calibration_days`
        and is scored on them. The final fit then uses all days. The offsets live on the fitted
        scale, so for prices the interval widens and narrows with the price level.
        """
        frame = frame[frame["y"].notna()]
        last_day = date.fromisoformat(frame["target_date"].max())
        cut = (last_day - timedelta(days=calibration_days)).isoformat()
        early, late = frame[frame["target_date"] <= cut], frame[frame["target_date"] > cut]

        fitted = self._fitted_scale(self._fit_boosters(early), late)
        y = _forward(self.target, late["y"].to_numpy(), late["ref"].to_numpy())
        zones = late["zone"].to_numpy()
        self.offsets = {
            zone: conformal_offset(
                fitted[zones == zone, 0], fitted[zones == zone, -1], y[zones == zone]
            )
            for zone in ZONES
            if (zones == zone).any()
        }
        self.boosters = self._fit_boosters(frame)
        self.meta = {
            "target": self.target,
            "trained_from": frame["target_date"].min(),
            "trained_through": frame["target_date"].max(),
            "n_rows": len(frame),
            "calibration_days": calibration_days,
            "features": self.features,
            "params": {**PARAMS, "rounds": ROUNDS},
            "quantiles": list(QUANTILES),
            "ranges": feature_ranges(frame, self.features),
        }
        return self

    def predict(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Columns q_low, q_mid and q_high, in the same row order as `frame`."""
        fitted = self._fitted_scale(self.boosters, frame)
        offset = frame["zone"].map(self.offsets).fillna(0.0).to_numpy()
        # A negative offset narrows the interval, but never past the median.
        fitted[:, 0] = np.minimum(fitted[:, 0] - offset, fitted[:, 1])
        fitted[:, -1] = np.maximum(fitted[:, -1] + offset, fitted[:, 1])
        values = _backward(self.target, fitted, frame["ref"].to_numpy())
        return pd.DataFrame(values, columns=["q_low", "q_mid", "q_high"], index=frame.index)

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        for quantile, booster in self.boosters.items():
            (directory / f"q{int(quantile * 100):02d}.txt").write_text(booster.model_to_string())
        (directory / "meta.json").write_text(
            json.dumps({"meta": self.meta, "offsets": self.offsets}, indent=2)
        )

    @classmethod
    def load(cls, directory: Path) -> QuantileModel:
        saved = json.loads((directory / "meta.json").read_text())
        meta = saved["meta"]
        model = cls(
            meta["target"], offsets=saved["offsets"], meta=meta, features=list(meta["features"])
        )
        for quantile in QUANTILES:
            text = (directory / f"q{int(quantile * 100):02d}.txt").read_text()
            model.boosters[quantile] = lgb.Booster(model_str=text)
        return model
