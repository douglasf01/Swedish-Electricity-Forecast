"""The daily run as four steps, one task each in the Databricks job.

    bronze    fetch new prices, consumption, load forecasts and weather into bronze
    silver    bring silver up to date with bronze
    gold      build the feature tables from silver
    forecast  score, check, judge, train and forecast from the gold tables, and publish

A fifth step, `check`, is not part of the daily run. It compares the gold tables with the
pandas features.

The last step is `elforecast.job.run` itself, given the Delta store and the gold tables.
"""

from __future__ import annotations

import logging
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pyspark.sql import SparkSession

from .. import ingest, job
from ..config import STOCKHOLM, TARGETS, Settings
from ..features import build_frame, load_inputs
from ..store import iso
from . import features, silver
from .store import LakeStore
from .tables import Lake

log = logging.getLogger("elforecast.lake")


def bronze(spark: SparkSession, lake: Lake, today: date, fetch=ingest.sync) -> dict:
    """Fetch into bronze. The first run in an empty lake loads the whole history."""
    store = LakeStore(spark, lake)
    fetched = fetch(store, today)
    store.close()
    return fetched


def refine(spark: SparkSession, lake: Lake) -> dict:
    return silver.refresh(spark, lake)


def gold(spark: SparkSession, lake: Lake, today: date) -> dict:
    """Rebuild the feature tables for every delivery day up to tomorrow. For today and later the
    live weather forecast is used, as when a forecast is issued."""
    obs = spark.table(lake.table("silver.obs"))
    weather = spark.table(lake.table("silver.weather"))
    live_from = pd.Timestamp(today, tz=STOCKHOLM)
    written = {}
    for target in TARGETS:
        frame = features.build_frame(
            obs, weather, target, job.first_day(), today + timedelta(days=1), live_from
        )
        features.write(frame, lake, target)
        written[target] = spark.table(lake.table(features.table(target))).count()
    return written


def check(spark: SparkSession, lake: Lake, today: date, tolerance: float = 1e-9) -> dict:
    """Build the features once more with pandas, from the same silver tables, and compare them
    with the gold tables. Raises if a value differs by more than the tolerance, relative to
    its size. Run the same day as the gold step, since both stop at tomorrow."""
    store = LakeStore(spark, lake)
    start, end = job.first_day(), today + timedelta(days=1)
    since = iso(pd.Timestamp(start, tz="UTC") - pd.Timedelta(days=30))
    inputs = load_inputs(store, since, live_from=pd.Timestamp(today, tz=STOCKHOLM))
    result = {}
    for target in TARGETS:
        expected = build_frame(inputs, target, start, end)
        actual = features.read(spark, lake, target)
        if set(actual.columns) != set(expected.columns) or len(actual) != len(expected):
            raise ValueError(f"{target}: gold has {actual.shape}, pandas has {expected.shape}")
        if not (actual["ts"].to_numpy() == expected["ts"].to_numpy()).all():
            raise ValueError(f"{target}: the rows are not the same hours")
        worst = 0.0
        for column in expected.columns:
            if expected[column].dtype.kind != "f":
                continue
            ours, theirs = actual[column].to_numpy(float), expected[column].to_numpy(float)
            if (np.isnan(ours) != np.isnan(theirs)).any():
                raise ValueError(f"{target}: {column} is missing in different rows")
            relative = np.abs(ours - theirs) / np.maximum(1.0, np.abs(theirs))
            worst = max(worst, float(np.nanmax(relative, initial=0.0)))
            if worst > tolerance:
                raise ValueError(f"{target}: {column} differs by {worst:.3g}")
        result[target] = {"rows": len(expected), "largest_difference": worst}
    return result


def forecast(
    spark: SparkSession,
    lake: Lake,
    settings: Settings,
    publish: Path | None = None,
    now: datetime | None = None,
) -> dict:
    """The daily routine on the lake. The model files and state.json are kept in
    `settings.data_dir`, and state.json is also copied to `publish`, where the web service
    reads it."""
    summary = job.run(
        settings,
        now=now,
        fetch=None,
        store=LakeStore(spark, lake),
        frames=lambda target: features.read(spark, lake, target),
    )
    if publish is not None:
        publish.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(settings.state_path, publish / settings.state_path.name)
    return summary


def run(
    spark: SparkSession,
    lake: Lake,
    settings: Settings,
    publish: Path | None = None,
    now: datetime | None = None,
    fetch=ingest.sync,
) -> dict:
    """All four steps in one go."""
    now = (now or datetime.now(STOCKHOLM)).astimezone(STOCKHOLM)
    if fetch is not None:
        log.info("bronze: %s", bronze(spark, lake, now.date(), fetch))
    log.info("silver: %s", refine(spark, lake))
    log.info("gold: %s", gold(spark, lake, now.date()))
    return forecast(spark, lake, settings, publish, now)
