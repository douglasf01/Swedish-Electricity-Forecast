"""Scores for a set of forecasts against the outcomes."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import QUANTILES


def pinball(y: np.ndarray, prediction: np.ndarray, quantile: float) -> np.ndarray:
    error = y - prediction
    return np.maximum(quantile * error, (quantile - 1) * error)


def score(frame: pd.DataFrame) -> dict[str, float]:
    """Scores for rows with the columns y, q_low, q_mid, q_high and naive."""
    frame = frame.dropna(subset=["y", "q_mid"])
    y = frame["y"].to_numpy()
    low, mid, high = (frame[c].to_numpy() for c in ("q_low", "q_mid", "q_high"))
    losses = [pinball(y, q, level) for q, level in zip((low, mid, high), QUANTILES, strict=True)]
    naive = frame["naive"].to_numpy()
    has_naive = ~np.isnan(naive)
    mae = float(np.mean(np.abs(y - mid)))
    mae_naive = float(np.mean(np.abs(y - naive)[has_naive])) if has_naive.any() else float("nan")
    # The skill compares on the hours where the naive forecast exists.
    mae_same_hours = float(np.mean(np.abs(y - mid)[has_naive])) if has_naive.any() else float("nan")
    return {
        "hours": len(frame),
        "mae": mae,
        "mae_naive": mae_naive,
        "skill": 1 - mae_same_hours / mae_naive if mae_naive else float("nan"),
        "pinball": float(np.mean(losses)),
        "covered": float(np.mean((y >= low) & (y <= high))),
        "width": float(np.mean(high - low)),
    }
